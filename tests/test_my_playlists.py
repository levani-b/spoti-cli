import json
from time import time

import httpx
import pytest
from textual.widgets import OptionList, Static

from spoti_cli.app import SpotiApp
from spoti_cli.playback import LivePlayback
from spoti_cli.screens.browser import Browser
from spoti_cli.screens.now_playing import NowPlaying
from spoti_cli.spotify.auth import (
    COLLABORATIVE_SCOPE,
    SCOPE,
    SpotifyAuth,
    Tokens,
    TokenStore,
)
from spoti_cli.spotify.client import SpotifyClient
from spoti_cli.spotify.errors import SignInRequired
from spoti_cli.spotify.search import SearchCategory


async def test_my_playlists_navigation_and_both_playback_modes(tmp_path) -> None:
    store = TokenStore("client-id", tmp_path)
    store.save(Tokens("access", "refresh", time() + 3600, SCOPE))
    offsets = []
    item_requests = []
    play_commands = []
    track = {"name": "Track One", "uri": "spotify:track:one", "duration_ms": 120000}

    def respond(request):
        path = request.url.path
        if path == "/v1/me/tracks":
            return httpx.Response(200, json={"items": [], "next": None})
        if path == "/v1/me/playlists":
            offset = request.url.params["offset"]
            assert request.url.params["limit"] == "20"
            offsets.append(offset)
            if offset == "0":
                return httpx.Response(
                    200,
                    json={
                        "items": [
                            {
                                "name": "Owned Mix",
                                "id": "owned",
                                "owner": {"display_name": "Me"},
                                "items": {"total": 1},
                            }
                        ],
                        "next": "https://api.spotify.com/v1/me/playlists?offset=20",
                    },
                )
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "name": "Followed Mix",
                            "id": "followed",
                            "owner": {"display_name": "DJ"},
                        },
                    ],
                    "next": None,
                },
            )
        if path.startswith("/v1/playlists/"):
            item_requests.append(path)
            if path == "/v1/playlists/followed/items":
                return httpx.Response(403)
            assert path == "/v1/playlists/owned/items"
            return httpx.Response(200, json={"items": [{"item": track}], "next": None})
        if path == "/v1/me/player/play":
            play_commands.append(json.loads(request.content))
            return httpx.Response(204)
        assert path == "/v1/me/player"
        if not play_commands:
            return httpx.Response(204)
        return httpx.Response(
            200,
            json={
                "item": track,
                "is_playing": True,
                "context": {"uri": play_commands[-1]["context_uri"]},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        client = SpotifyClient(http, SpotifyAuth(http, "client-id", store))
        playback = LivePlayback(client.get_playback, send=client.send_command)
        app = SpotiApp(
            playback,
            context_tracks=client.get_context_tracks,
            saved_items=client.get_saved_items,
        )
        async with app.run_test(size=(65, 22)) as pilot:
            await app.workers.wait_for_complete()
            await pilot.press("ctrl+g", "tab", "enter")
            await app.workers.wait_for_complete()
            await pilot.press("tab")
            assert app.screen.focused is app.screen.query_one("#list-playlist")
            library = app.screen
            assert isinstance(library, Browser)
            rows = library.query_one("#list-playlist", OptionList)
            assert str(rows.get_option_at_index(0).prompt) == "  Owned Mix"
            await pilot.press("down")
            await app.workers.wait_for_complete()
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            assert app.screen.query_one("#detail-tracks", OptionList).option_count == 1
            assert rows.active_index == 0
            rows.focus()
            await pilot.press("down")
            assert rows.highlighted == 1 and rows.active_index == 0
            rows.highlighted = 0
            app.screen.query_one("#detail-tracks", OptionList).focus()
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            await pilot.press("escape", "down")
            assert app.screen is library
            assert str(rows.get_option_at_index(1).prompt) == "  Followed Mix"
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            assert "own or collaborate" in str(
                app.screen.query_one("#detail-status", Static).render()
            )
            await pilot.press("P")
            await app.workers.wait_for_complete()
            assert "Playing · Track One" in str(
                app.screen.query_one("#mini-player", Static).render()
            )
            await pilot.press("escape")
            assert app.screen is library
            assert library.library.category is SearchCategory.PLAYLIST
            assert rows.highlighted == 1
            await pilot.press("escape")
            assert isinstance(app.screen, NowPlaying)

    assert offsets == ["0", "20"]
    assert item_requests == [
        "/v1/playlists/owned/items",
        "/v1/playlists/followed/items",
    ]
    assert play_commands == [
        {"context_uri": "spotify:playlist:owned", "offset": {"position": 0}},
        {"context_uri": "spotify:playlist:followed"},
    ]


async def test_playlist_list_permission_failure_and_retry(tmp_path) -> None:
    store = TokenStore("client-id", tmp_path)
    store.save(
        Tokens(
            "old",
            "refresh",
            time() + 3600,
            " ".join(scope for scope in SCOPE.split() if scope != COLLABORATIVE_SCOPE),
        )
    )
    playlist_calls = 0

    def respond(request):
        nonlocal playlist_calls
        if request.url.path == "/v1/me/playlists":
            playlist_calls += 1
            if playlist_calls == 1:
                return httpx.Response(503)
        return httpx.Response(200, json={"items": [], "next": None})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        client = SpotifyClient(http, SpotifyAuth(http, "client-id", store))
        with pytest.raises(SignInRequired, match="collaborative playlists"):
            await client.get_saved_items(SearchCategory.PLAYLIST, 0)
        assert playlist_calls == 0
        store.save(Tokens("new", "refresh", time() + 3600, SCOPE))
        app = SpotiApp(LivePlayback(), saved_items=client.get_saved_items)
        async with app.run_test() as pilot:
            await pilot.press("ctrl+g", "tab", "enter")
            await app.workers.wait_for_complete()
            await pilot.press("tab")
            assert app.screen.focused is app.screen.query_one("#list-playlist")
            status = app.screen.query_one("#status-playlist", Static)
            assert "could not load your playlists (503)" in str(status.render())
            await pilot.press("r")
            await app.workers.wait_for_complete()
            assert "No playlists" in str(status.render())
    assert playlist_calls == 2
