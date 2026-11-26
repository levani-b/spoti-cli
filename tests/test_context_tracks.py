import json
from time import time

import httpx
import pytest
from textual.widgets import Input, OptionList, Static

from spoti_cli.app import SpotiApp
from spoti_cli.playback import LivePlayback
from spoti_cli.spotify.auth import SCOPE, SpotifyAuth, Tokens, TokenStore
from spoti_cli.spotify.client import SpotifyClient
from spoti_cli.spotify.errors import SignInRequired, SpotifyError
from spoti_cli.spotify.search import SearchCategory


def item(title: str, identifier: str, **fields) -> dict:
    return {
        "name": title,
        "uri": f"spotify:track:{identifier}",
        "artists": [{"name": "Artist"}],
        "duration_ms": 120000,
        **fields,
    }


@pytest.mark.parametrize("kind", ["album", "playlist"])
async def test_browse_page_and_play_exact_context_position(tmp_path, kind) -> None:
    store = TokenStore("client-id", tmp_path)
    store.save(Tokens("access", "refresh", time() + 3600, SCOPE))
    uri = f"spotify:{kind}:abc"
    endpoint = "/v1/albums/abc/tracks" if kind == "album" else "/v1/playlists/abc/items"
    current = item("Before", "before")
    duplicate = item("Duplicate", "duplicate")
    pages = []
    commands = []

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal current
        if request.url.path == "/v1/search":
            category = request.url.params["type"]
            if category == "track":
                return httpx.Response(200, json={"tracks": {"items": [current]}})
            return httpx.Response(
                200,
                json={
                    f"{category}s": {
                        "items": [
                            {
                                "name": f"Test {kind}",
                                "uri": uri,
                                "artists": [{"name": "Artist"}],
                                "owner": {"display_name": "Owner"},
                                "release_date": "2026",
                            }
                        ]
                    }
                },
            )
        if request.url.path == endpoint:
            offset = int(request.url.params["offset"])
            pages.append(offset)
            assert request.url.params["limit"] == "20"
            entries = (
                [duplicate, None, item("Blocked", "blocked", is_playable=False)]
                if not offset
                else [duplicate]
            )
            if kind == "playlist":
                entries = [{"item": entry} for entry in entries]
            return httpx.Response(
                200,
                json={
                    "items": entries,
                    "next": f"https://api.spotify.com{endpoint}?offset=3"
                    if not offset
                    else None,
                },
            )
        if request.method == "PUT":
            assert request.url.path == "/v1/me/player/play"
            commands.append(json.loads(request.content))
            if len(commands) == 1:
                return httpx.Response(
                    404, json={"error": {"reason": "NO_ACTIVE_DEVICE"}}
                )
            current = duplicate
            return httpx.Response(204)
        assert request.url.path == "/v1/me/player"
        return httpx.Response(200, json={"item": current, "is_playing": True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        auth = SpotifyAuth(http, "client-id", store)
        client = SpotifyClient(http, auth)
        playback = LivePlayback(client.get_playback, auth.sign_in, client.send_command)
        app = SpotiApp(playback, client.search, client.get_context_tracks)
        async with app.run_test(size=(60, 20)) as pilot:
            await app.workers.wait_for_complete()
            await pilot.pause()
            screen = app.screen
            query = screen.query_one(Input)
            query.value = "original query"
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            await pilot.press("3" if kind == "album" else "4")
            await app.workers.wait_for_complete()
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            tracks = screen.query_one("#detail-tracks", OptionList)
            tracks.focus()
            await pilot.pause()
            meta = str(screen.query_one("#detail-metadata", Static).render())
            assert f"Test {kind}" in meta
            assert ("Artist: Artist" if kind == "album" else "Owner: Owner") in meta
            assert screen.focused is tracks
            assert tracks.option_count == 3
            assert tracks.get_option_at_index(1).disabled
            assert tracks.get_option_at_index(2).disabled
            assert (
                tracks.render_line(0).text.startswith(">   1.")
                and "Duplicate" in tracks.render_line(0).text
            )
            await pilot.press("down")
            await app.workers.wait_for_complete()
            assert tracks.option_count == 4
            await pilot.press("down")
            assert tracks.highlighted == 3
            assert any(
                tracks.render_line(y).text.startswith(">")
                and "Duplicate" in tracks.render_line(y).text
                for y in range(tracks.size.height)
            )
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            assert "No active Spotify device" in str(
                screen.query_one("#detail-status", Static).render()
            )
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            assert "Playing · Duplicate" in str(
                screen.query_one("#mini-player", Static).render()
            )
            await pilot.press("escape")
            assert not screen.search.has_class("show-detail")
            assert query.value == "original query"
            assert screen.search.category is SearchCategory(kind)
    assert pages == [0, 3]
    assert commands == [{"context_uri": uri, "offset": {"position": 3}}] * 2


async def test_context_track_api_errors_and_empty_page(tmp_path) -> None:
    store = TokenStore("client-id", tmp_path)
    store.save(Tokens("access", "refresh", time() + 3600, SCOPE))
    responses = iter(
        [
            httpx.Response(200, json={"items": [], "next": None}),
            httpx.Response(403),
            httpx.Response(500),
        ]
    )
    transport = httpx.MockTransport(lambda _: next(responses))
    async with httpx.AsyncClient(transport=transport) as http:
        client = SpotifyClient(http, SpotifyAuth(http, "client-id", store))
        page = await client.get_context_tracks("spotify:album:abc")
        assert not page.tracks and page.next_offset is None
        with pytest.raises(SpotifyError, match="own or collaborate"):
            await client.get_context_tracks("spotify:playlist:abc")
        with pytest.raises(SpotifyError, match="could not load these tracks"):
            await client.get_context_tracks("spotify:album:abc")

        store.save(Tokens("old", "refresh", time() + 3600, "user-read-playback-state"))
        old_client = SpotifyClient(http, SpotifyAuth(http, "client-id", store))
        with pytest.raises(SignInRequired, match="read playlist tracks"):
            await old_client.get_context_tracks("spotify:playlist:abc")
