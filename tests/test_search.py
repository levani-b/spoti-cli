import asyncio
import json
from time import time

import httpx
from textual.widgets import Input, OptionList, Static

from spoti_cli.app import SpotiApp
from spoti_cli.playback import LivePlayback, Track
from spoti_cli.screens.now_playing import NowPlaying
from spoti_cli.screens.search import Search
from spoti_cli.spotify.auth import SCOPE, SpotifyAuth, Tokens, TokenStore
from spoti_cli.spotify.client import SpotifyClient
from spoti_cli.spotify.errors import SpotifyError


def track_item(title: str, artist: str, identifier: str) -> dict:
    return {
        "name": title,
        "artists": [{"name": artist}],
        "duration_ms": 180000,
        "uri": f"spotify:track:{identifier}",
    }


async def test_search_navigate_play_and_return(tmp_path) -> None:
    store = TokenStore("client-id", tmp_path)
    store.save(Tokens("access", "refresh", time() + 3600, SCOPE))
    current = track_item("Current track", "Current artist", "current")
    tracks = [
        track_item(f"Night Relay {index}", f"Artist {index}", str(index))
        for index in range(10)
    ]
    selected = []

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal current
        assert request.headers["Authorization"] == "Bearer access"
        if request.url.path == "/v1/search":
            assert request.method == "GET"
            assert dict(request.url.params) == {
                "q": "track:night relay",
                "type": "track",
                "limit": "10",
            }
            return httpx.Response(200, json={"tracks": {"items": tracks}})
        if request.method == "PUT":
            assert request.url.path == "/v1/me/player/play"
            payload = json.loads(request.content)
            selected.extend(payload["uris"])
            current = tracks[8]
            return httpx.Response(204)
        assert request.url.path == "/v1/me/player"
        return httpx.Response(
            200, json={"item": current, "is_playing": True, "progress_ms": 0}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        auth = SpotifyAuth(http, "client-id", store)
        client = SpotifyClient(http, auth)
        playback = LivePlayback(client.get_playback, auth.sign_in, client.send_command)
        app = SpotiApp(playback, client.search_tracks)
        async with app.run_test(size=(54, 16)) as pilot:
            await app.workers.wait_for_complete()
            await pilot.press("/")
            assert isinstance(app.screen, Search)
            mini = app.screen.query_one("#mini-player", Static)
            assert "Playing · Current track" in str(mini.render())
            query = app.screen.query_one(Input)
            query.value = "night relay"
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            results = app.screen.query_one(OptionList)
            assert results.option_count == 10
            assert (
                str(results.get_option_at_index(0).prompt)
                == "> Night Relay 0 · Artist 0"
            )
            assert app.screen.focused is results
            await pilot.press(*(["down"] * 9), "up")
            assert results.highlighted == 8
            assert (
                str(results.get_option_at_index(0).prompt)
                == "  Night Relay 0 · Artist 0"
            )
            assert (
                str(results.get_option_at_index(8).prompt)
                == "> Night Relay 8 · Artist 8"
            )
            assert results.scroll_y > 0
            assert mini.region.bottom <= app.screen.size.height
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            assert selected == ["spotify:track:8"]
            assert "Playing · Night Relay 8" in str(mini.render())
            await pilot.press("escape")
            assert isinstance(app.screen, NowPlaying)
            await pilot.pause(0.3)
            assert (
                str(app.screen.query_one("#track-title", Static).render())
                == "Night Relay 8"
            )


async def test_newer_search_wins_even_if_old_search_returns_after_cancellation() -> (
    None
):
    started = asyncio.Event()
    requested = []

    async def search(query: str) -> list[Track]:
        requested.append(query)
        if query == "old":
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await asyncio.sleep(0.05)
                return [Track("Old result", "Old artist", 180, "spotify:track:old")]
        if query == "error":
            raise SpotifyError("Search is temporarily unavailable.")
        if query == "empty":
            return []
        return [Track("New result", "New artist", 180, "spotify:track:new")]

    app = SpotiApp(LivePlayback(), search)
    async with app.run_test() as pilot:
        await pilot.press("/")
        query = app.screen.query_one(Input)
        results = app.screen.query_one(OptionList)
        status = app.screen.query_one("#search-status", Static)
        query.value = "old"
        await pilot.press("enter")
        await asyncio.wait_for(started.wait(), timeout=1)
        query.value = "new"
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        assert results.option_count == 1
        assert str(results.get_option_at_index(0).prompt) == "> New result · New artist"
        for value, message in (
            ("empty", "No tracks found."),
            ("error", "Search is temporarily unavailable."),
            ("", "Enter a track name to search."),
        ):
            query.focus()
            query.value = value
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            assert results.option_count == 0
            assert str(status.render()) == message
    assert requested == ["old", "new", "empty", "error"]
