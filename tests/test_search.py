import asyncio
import json
from time import time

import httpx
from textual.widgets import Input, OptionList, Static, Tabs

from spoti_cli.app import SpotiApp
from spoti_cli.playback import LivePlayback
from spoti_cli.screens.browser import Browser
from spoti_cli.screens.now_playing import NowPlaying
from spoti_cli.spotify.auth import SCOPE, SpotifyAuth, Tokens, TokenStore
from spoti_cli.spotify.client import SpotifyClient
from spoti_cli.spotify.errors import SpotifyError
from spoti_cli.spotify.search import SearchCategory, SearchResult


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
        app = SpotiApp(playback, client.search)
        async with app.run_test(size=(54, 16)) as pilot:
            await app.workers.wait_for_complete()
            await pilot.press("ctrl+g")
            assert isinstance(app.screen, Browser)
            mini = app.screen.query_one("#mini-player", Static)
            assert "Playing · Current track" in str(mini.render())
            query = app.screen.query_one(Input)
            query.value = "night relay"
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            results = app.screen.query_one("#search-results", OptionList)
            assert results.option_count == 10
            assert (
                str(results.get_option_at_index(0).prompt)
                == "  Night Relay 0 · Artist 0"
            )
            await pilot.press("shift+tab")
            assert app.screen.focused is results
            await pilot.press(*(["down"] * 9), "up")
            assert results.highlighted == 8
            assert (
                str(results.get_option_at_index(0).prompt)
                == "  Night Relay 0 · Artist 0"
            )
            assert (
                str(results.get_option_at_index(8).prompt)
                == "  Night Relay 8 · Artist 8"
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

    async def search(query: str, category: SearchCategory) -> list[SearchResult]:
        assert category is SearchCategory.TRACK
        requested.append(query)
        if query == "old":
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await asyncio.sleep(0.05)
                return [SearchResult("Old result", "Old artist", "spotify:track:old")]
        if query == "error":
            raise SpotifyError("Search is temporarily unavailable.")
        if query == "empty":
            return []
        return [SearchResult("New result", "New artist", "spotify:track:new")]

    app = SpotiApp(LivePlayback(), search)
    async with app.run_test() as pilot:
        await pilot.press("ctrl+g")
        query = app.screen.query_one(Input)
        results = app.screen.query_one("#search-results", OptionList)
        status = app.screen.query_one("#search-status", Static)
        query.value = "old"
        await pilot.press("enter")
        await asyncio.wait_for(started.wait(), timeout=1)
        await pilot.press("slash")
        query.value = "new"
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        assert results.option_count == 1
        assert str(results.get_option_at_index(0).prompt) == "  New result · New artist"
        for value, message in (
            ("empty", "No tracks found."),
            ("error", "Search is temporarily unavailable."),
        ):
            query.focus()
            query.value = value
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            assert results.option_count == 0
            assert str(status.render()) == message
    assert requested == ["old", "new", "empty", "error"]


async def test_search_categories_and_metadata_details(tmp_path) -> None:
    store = TokenStore("client-id", tmp_path)
    store.save(Tokens("access", "refresh", time() + 3600, SCOPE))
    pages = {
        "artist": [{"name": "Relay", "genres": ["rock"]}, {"name": "Relay Duo"}],
        "album": [
            {
                "name": "Relay Live",
                "artists": [{"name": "Relay"}],
                "release_date": "2025",
                "total_tracks": 9,
            }
        ],
        "playlist": [
            None,
            {"name": "Relay Mix", "owner": {"display_name": "Listener"}},
            {"name": "Relay Archive", "owner": None},
        ],
        "track": [track_item("Relay", "Artist", "relay")],
    }
    requests = []

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/v1/search"
        params = dict(request.url.params)
        requests.append(params)
        category = params["type"]
        if params["q"] == "unavailable":
            return httpx.Response(403)
        return httpx.Response(200, json={f"{category}s": {"items": pages[category]}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        client = SpotifyClient(http, SpotifyAuth(http, "client-id", store))
        app = SpotiApp(LivePlayback(), client.search)
        async with app.run_test(size=(54, 16)) as pilot:
            await pilot.press("ctrl+g")
            screen = app.screen
            tabs = screen.query_one(Tabs)
            query = screen.query_one(Input)
            results = screen.query_one("#search-results", OptionList)
            detail = screen.query_one("#detail-metadata", Static)
            mini = screen.query_one("#mini-player", Static)
            assert tabs.active == "track"
            assert tabs.tab_count == 4
            await pilot.press("1", "9", "7", "9")
            assert query.value == "1979"
            query.value = "relay"
            await pilot.press("enter")
            await app.workers.wait_for_complete()

            for key, category, row, metadata in (
                ("2", "artist", "  Relay", "Genres: rock"),
                ("3", "album", "  Relay Live · Relay", "Year: 2025"),
                ("4", "playlist", "  Relay Mix · Listener", "Owner: Listener"),
            ):
                screen.query_one("#browser-sections", OptionList).focus()
                await pilot.press(key)
                await app.workers.wait_for_complete()
                assert tabs.active == category
                assert query.value == "relay"
                assert str(results.get_option_at_index(0).prompt) == row
                await pilot.press("f6", "enter")
                assert screen.search.has_class("show-detail")
                assert metadata in str(detail.render())
                assert mini.region.height > 0
                assert mini.region.bottom <= screen.size.height
                await pilot.press("escape")
                assert not screen.search.has_class("show-detail")
                assert screen.focused is results
                assert query.value == "relay"

            await pilot.press("down")
            assert str(results.get_option_at_index(1).prompt) == "  Relay Archive"
            await pilot.press("enter")
            assert "No additional metadata available." in str(detail.render())
            await pilot.press("escape", "1")
            await app.workers.wait_for_complete()
            assert tabs.active == "track"

            screen.query_one("#browser-sections", OptionList).focus()
            await pilot.press("4")
            await app.workers.wait_for_complete()
            query.focus()
            query.value = "unavailable"
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            assert results.option_count == 0
            assert "Spotify search failed" in str(
                screen.query_one("#search-status", Static).render()
            )

    assert requests == [
        {"q": "track:relay", "type": "track", "limit": "10"},
        *(
            {"q": "relay", "type": category, "limit": "10"}
            for category in ("artist", "album", "playlist")
        ),
        {"q": "track:relay", "type": "track", "limit": "10"},
        {"q": "relay", "type": "playlist", "limit": "10"},
        {"q": "unavailable", "type": "playlist", "limit": "10"},
    ]


async def test_tab_change_ignores_old_category_results() -> None:
    started = asyncio.Event()

    async def search(query: str, category: SearchCategory) -> list[SearchResult]:
        assert query == "relay"
        if category is SearchCategory.TRACK:
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await asyncio.sleep(0.05)
                return [SearchResult("Old track")]
        assert category is SearchCategory.ARTIST
        return [SearchResult("Current artist")]

    app = SpotiApp(LivePlayback(), search)
    async with app.run_test() as pilot:
        await pilot.press("ctrl+g")
        app.screen.query_one(Input).value = "relay"
        await pilot.press("enter")
        await asyncio.wait_for(started.wait(), timeout=1)
        await pilot.press("tab", "2")
        await app.workers.wait_for_complete()
        results = app.screen.query_one("#search-results", OptionList)
        assert results.option_count == 1
        assert str(results.get_option_at_index(0).prompt) == "  Current artist"
