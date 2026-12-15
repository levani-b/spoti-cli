import asyncio
import json
from time import time

import httpx
import pytest
from textual.widgets import Input, OptionList, Static, Tabs

from spoti_cli.app import SpotiApp
from spoti_cli.playback import ContextPlayback, LivePlayback, PlaybackCommand
from spoti_cli.screens.browser import Browser
from spoti_cli.screens.now_playing import NowPlaying
from spoti_cli.spotify.auth import SCOPE, SpotifyAuth, Tokens, TokenStore
from spoti_cli.spotify.client import SpotifyClient
from spoti_cli.spotify.errors import SpotifyError
from spoti_cli.spotify.search import (
    ContextTrack,
    LibraryPage,
    ReleasePage,
    SearchCategory,
    SearchResult,
    TrackPage,
)
from spoti_cli.widgets.loading import LoadingStatus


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
            await pilot.pause()
            assert isinstance(app.screen, Browser)
            mini = app.screen.query_one("#mini-player", Static)
            assert "▶ Current track" in str(mini.render())
            query = app.screen.query_one(Input)
            query.value = "night relay"
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            results = app.screen.query_one("#search-results", OptionList)
            assert results.option_count == 10
            assert (
                results.get_option_at_index(0).prompt.song == "Night Relay 0"
                and results.get_option_at_index(0).prompt.artist == "Artist 0"
            )
            assert app.screen.focused is results
            await pilot.press(*(["down"] * 9), "up")
            assert results.highlighted == 8
            assert (
                results.get_option_at_index(0).prompt.song == "Night Relay 0"
                and results.get_option_at_index(0).prompt.artist == "Artist 0"
            )
            assert (
                results.get_option_at_index(8).prompt.song == "Night Relay 8"
                and results.get_option_at_index(8).prompt.artist == "Artist 8"
            )
            assert results.scroll_y > 0
            assert mini.region.bottom <= app.screen.size.height
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            assert selected == ["spotify:track:8"]
            assert "▶ Night Relay 8" in str(mini.render())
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
        await pilot.pause()
        query = app.screen.query_one(Input)
        results = app.screen.query_one("#search-results", OptionList)
        status = app.screen.query_one("#search-status", LoadingStatus)
        query.value = "old"
        await pilot.press("enter")
        await asyncio.wait_for(started.wait(), timeout=1)
        assert status.is_loading
        frame = str(status.render())
        await pilot.pause(0.25)
        assert str(status.render()) != frame
        await pilot.press("slash")
        assert query.has_focus
        query.value = "new"
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        assert not status.is_loading
        assert results.option_count == 1
        assert (
            results.get_option_at_index(0).prompt.song == "New result"
            and results.get_option_at_index(0).prompt.artist == "New artist"
        )
        for value, message in (
            ("empty", "No tracks found."),
            ("error", "Search is temporarily unavailable."),
        ):
            query.focus()
            query.value = value
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            assert not status.is_loading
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
            await pilot.pause()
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
                ("3", "album", "  Relay Live · Relay", "· 2025"),
                ("4", "playlist", "  Relay Mix · Listener", "Playlist · Listener"),
            ):
                screen.query_one("#browser-sections", OptionList).focus()
                await pilot.press(key)
                await app.workers.wait_for_complete()
                assert tabs.active == category
                assert query.value == "relay"
                assert str(results.get_option_at_index(0).prompt) == row
                await pilot.press("tab", "tab", "enter")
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
            # Without an owner or count, the muted line names only the kind.
            assert str(detail.render()).splitlines() == ["Relay Archive", "Playlist"]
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
        await pilot.pause()
        app.screen.query_one(Input).value = "relay"
        await pilot.press("enter")
        await asyncio.wait_for(started.wait(), timeout=1)
        await pilot.press("2")
        await app.workers.wait_for_complete()
        results = app.screen.query_one("#search-results", OptionList)
        assert results.option_count == 1
        assert str(results.get_option_at_index(0).prompt) == "  Current artist"


@pytest.mark.parametrize(
    ("key", "category", "nested", "move_during_load"),
    [
        ("2", SearchCategory.ARTIST, False, False),
        ("2", SearchCategory.ARTIST, True, False),
        ("2", SearchCategory.ARTIST, False, True),
        ("3", SearchCategory.ALBUM, False, False),
        ("4", SearchCategory.PLAYLIST, False, False),
    ],
)
async def test_search_details_restore_origin_selection_and_scroll(
    key, category, nested, move_during_load
):

    requests = []
    library_requests = []
    started = asyncio.Event()
    release = asyncio.Event()
    release_calls = []
    playback_calls = []
    albums = [
        SearchResult(f"Release {index}", uri=f"spotify:album:release{index}")
        for index in range(26)
    ]

    async def search(query, kind):
        requests.append((query, kind))
        return [
            SearchResult(f"Result {index}", uri=f"spotify:{kind}:id{index}")
            for index in range(26)
        ]

    async def saved(kind, offset):
        library_requests.append(kind)
        return LibraryPage([], None)

    async def releases(uri, group, offset):
        release_calls.append(uri)
        started.set()
        if move_during_load:
            await release.wait()
        return ReleasePage(albums, None)

    async def tracks(uri, offset):
        return TrackPage(
            [ContextTrack(0, SearchResult("A Song", uri="spotify:track:song"))], None
        )

    async def send(command, target):
        playback_calls.append((command, target))

    app = SpotiApp(LivePlayback(send=send), search, tracks, releases, saved_items=saved)
    async with app.run_test(size=(90, 22)) as pilot:
        await pilot.pause()
        browser = app.screen
        field = browser.query_one("#search-query", Input)
        field.value = "example"
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        await pilot.press(key)
        await app.workers.wait_for_complete()
        await pilot.press("end", "up")
        await pilot.pause()
        results = browser.query_one("#search-results", OptionList)
        assert browser.focused is results
        selected = results.highlighted
        scroll = results.scroll_offset
        assert selected == 24 and scroll.y > 0

        await pilot.press("enter")
        if category is SearchCategory.ARTIST and move_during_load:
            await asyncio.wait_for(started.wait(), 2)
            await pilot.press("tab")
            assert browser.focused is field
            release.set()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert browser.search.has_class("show-detail")
        assert not browser.library.display
        assert browser.query_one("#browser-sections").active_index is None

        assert browser.query_one(Tabs).active == category.value
        assert field.value == "example"

        if category is SearchCategory.ARTIST:
            artist_rows = browser.query_one("#artist-releases", OptionList)
            if move_during_load:
                assert browser.focused is field
                await pilot.press("shift+tab")
            assert browser.focused is artist_rows
            if nested:
                await pilot.press("end", "up")
                await pilot.pause()
                artist_scroll = artist_rows.scroll_offset
                assert artist_scroll.y > 0
                await pilot.press("enter")
                await app.workers.wait_for_complete()
                album_uri = "spotify:album:release24"
                assert browser.search.opened_album().uri == album_uri
                track_rows = browser.query_one("#detail-tracks", OptionList)
                assert browser.focused is track_rows
                await pilot.press("enter")
                await app.workers.wait_for_complete()
                assert browser.search.opened_album().uri == album_uri
                assert browser.focused is track_rows and track_rows.highlighted == 0
                assert browser.query_one(Tabs).active == "artist"
                assert playback_calls == [
                    (
                        PlaybackCommand.PLAY,
                        ContextPlayback(album_uri, 0, "spotify:track:song"),
                    )
                ]
                await pilot.press("escape")
                assert browser.focused is artist_rows
                assert artist_rows.highlighted == 24
                assert artist_rows.scroll_offset == artist_scroll
        else:
            assert browser.focused is browser.query_one("#detail-tracks")
        await pilot.press("escape")
        await pilot.pause()
        assert browser.focused is results
        assert results.highlighted == selected
        assert results.scroll_offset == scroll
        assert field.value == "example"
        assert browser.search.category is category
        assert browser.query_one(Tabs).active == category.value
        assert not browser.library.display
        assert browser.query_one("#browser-content").has_class("active-section")
        if category is SearchCategory.ALBUM:
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            await pilot.press("slash", "enter")
            assert browser.focused is results
            assert results.highlighted == selected
            assert results.scroll_offset == scroll
        if nested:
            await pilot.press("3")
            await app.workers.wait_for_complete()
            assert browser.focused is results
            assert browser.query_one(Tabs).active == "album"
            await pilot.press("4", "down")
            await app.workers.wait_for_complete()
            assert browser.focused is results
            playlist_row = results.highlighted
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            assert browser.search.opened_playlist() is not None
            await pilot.press("escape")
            assert browser.focused is results and results.highlighted == playlist_row
            assert field.value == "example"
            assert browser.query_one(Tabs).active == "playlist"
    expected = [("example", SearchCategory.TRACK), ("example", category)]
    if nested:
        expected.extend(
            [("example", SearchCategory.ALBUM), ("example", SearchCategory.PLAYLIST)]
        )
    assert requests == expected
    assert library_requests == [SearchCategory.PLAYLIST]
    assert release_calls == (
        ["spotify:artist:id24"] if category is SearchCategory.ARTIST else []
    )


async def test_category_keys_keep_submitted_search_results_focused():
    artist_started = asyncio.Event()
    release_artists = asyncio.Event()
    requests = []
    sidebar_requests = []

    async def search(query, category):
        requests.append((query, category))
        if category is SearchCategory.ARTIST:
            artist_started.set()
            await release_artists.wait()
        return [
            SearchResult(
                f"{category.title()} {index}", uri=f"spotify:{category}:id{index}"
            )
            for index in range(2)
        ]

    async def saved(category, offset):
        sidebar_requests.append(category)
        return LibraryPage([], None)

    app = SpotiApp(LivePlayback(), search, saved_items=saved)
    async with app.run_test() as pilot:
        await pilot.press(*"radiohead", "enter", "2")
        await asyncio.wait_for(artist_started.wait(), 2)
        browser = app.screen
        field = browser.query_one("#search-query", Input)
        rows = browser.query_one("#search-results", OptionList)
        tabs = browser.query_one(Tabs)
        assert tabs.active == "artist"
        assert browser.focused is rows
        assert rows.option_count == 0
        assert browser.query_one("#browser-content").has_class("active-section")
        release_artists.set()
        await app.workers.wait_for_complete()
        for key, category in (
            (None, SearchCategory.ARTIST),
            ("1", SearchCategory.TRACK),
            ("3", SearchCategory.ALBUM),
            ("4", SearchCategory.PLAYLIST),
        ):
            if key:
                await pilot.press(key)
                await app.workers.wait_for_complete()
            assert tabs.active == category.value
            assert browser.focused is rows and field.value == "radiohead"
            assert rows.highlighted == 0
            await pilot.press("down")
            assert rows.highlighted == 1
            assert not browser.library.display
            assert browser.library.playlist_rows.active_index is None

        before = requests[:]
        await pilot.press("4")
        assert rows.highlighted == 1
        assert requests == before
        await pilot.press("slash", "1", "2", "3", "4")
        assert browser.focused is field and field.value == "1234"
        assert tabs.active == "playlist"
    assert all(query == "radiohead" for query, _ in before)
    assert sidebar_requests == [SearchCategory.PLAYLIST]


async def test_empty_search_category_keeps_category_keys_available():
    async def search(query, category):
        if category is SearchCategory.ARTIST:
            return []
        return [SearchResult("Radiohead", uri=f"spotify:{category}:record")]

    app = SpotiApp(LivePlayback(), search)
    async with app.run_test() as pilot:
        await pilot.press(*"radiohead", "enter", "2")
        await app.workers.wait_for_complete()
        browser = app.screen
        rows = browser.query_one("#search-results", OptionList)
        assert browser.focused is rows and rows.option_count == 0
        assert browser.query_one(Tabs).active == "artist"
        await pilot.press("3")
        await app.workers.wait_for_complete()
        assert browser.focused is rows and rows.option_count == 1
        assert browser.query_one(Tabs).active == "album"
        await pilot.press("tab", "tab", "tab", "tab")
        assert browser.focused is rows


@pytest.mark.parametrize(
    ("origin_key", "destination_key", "destination", "nested"),
    [
        ("2", "3", SearchCategory.ALBUM, True),
        ("2", "4", SearchCategory.PLAYLIST, False),
        ("4", "1", SearchCategory.TRACK, False),
        ("2", "2", SearchCategory.ARTIST, False),
    ],
)
async def test_category_keys_leave_search_details_for_requested_results(
    origin_key, destination_key, destination, nested
):
    requests = []
    played = []
    release_album = SearchResult("OK Computer", uri="spotify:album:computer")

    async def search(query, category):
        requests.append((query, category))
        return [
            SearchResult(
                f"{category.title()} {index}", uri=f"spotify:{category}:id{index}"
            )
            for index in range(26)
        ]

    async def releases(uri, group, offset):
        return ReleasePage([release_album], None)

    async def tracks(uri, offset):
        return TrackPage(
            [ContextTrack(0, SearchResult("Song", uri="spotify:track:song"))], None
        )

    async def send(command, target):
        played.append((command, target))

    app = SpotiApp(LivePlayback(send=send), search, tracks, releases)
    async with app.run_test(size=(90, 22)) as pilot:
        await pilot.press(*"Radiohead", "enter", origin_key)
        await app.workers.wait_for_complete()
        browser = app.screen
        rows = browser.query_one("#search-results", OptionList)
        tabs = browser.query_one(Tabs)
        original_category = browser.search.category
        await pilot.press("end", "up")
        await pilot.pause()
        original_scroll = rows.scroll_offset
        assert rows.highlighted == 24 and original_scroll.y > 0
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        if nested:
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            assert browser.search.opened_album() == release_album
            assert browser.focused is browser.query_one("#detail-tracks")
            assert played == [
                (
                    PlaybackCommand.PLAY,
                    ContextPlayback(release_album.uri, 0, "spotify:track:song"),
                )
            ]
        assert browser.search.has_class("show-detail")

        await pilot.press(destination_key)
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert tabs.active == destination.value
        assert browser.focused is rows and not browser.search.has_class("show-detail")
        assert browser.query_one("#search-query", Input).value == "Radiohead"
        assert not browser.library.display
        assert browser.query_one("#browser-content").has_class("active-section")

        if original_category is destination:
            assert rows.highlighted == 24 and rows.scroll_offset == original_scroll
            assert requests.count(("Radiohead", destination)) == 1
        else:
            await pilot.press("down")
            assert rows.highlighted == 1
            await pilot.press(origin_key)
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert browser.focused is rows and rows.highlighted == 24
            assert rows.scroll_offset == original_scroll
            await pilot.press(destination_key)
            await app.workers.wait_for_complete()
            assert rows.highlighted == 1

        await pilot.press("escape")
        assert isinstance(app.screen, NowPlaying)
        await pilot.press("ctrl+g")
        assert app.screen is browser and browser.focused is rows
        assert tabs.active == destination.value
    assert all(query == "Radiohead" for query, _ in requests)


@pytest.mark.parametrize("source", [SearchCategory.ALBUM, SearchCategory.PLAYLIST])
async def test_category_keys_leave_library_and_my_playlist_details_alone(source):
    requests = []

    async def search(query, category):
        requests.append((query, category))
        return [SearchResult("Search result", uri="spotify:track:search")]

    async def saved(category, offset):
        if category is source:
            return LibraryPage(
                [SearchResult("Saved item", uri=f"spotify:{category}:item")], None
            )
        return LibraryPage([], None)

    async def tracks(uri, offset):
        return TrackPage(
            [ContextTrack(0, SearchResult("Track", uri="spotify:track:track"))], None
        )

    app = SpotiApp(LivePlayback(), search, tracks, saved_items=saved)
    async with app.run_test() as pilot:
        await pilot.press(*"query", "enter")
        await app.workers.wait_for_complete()
        await pilot.press("tab", "tab")
        if source is SearchCategory.ALBUM:
            await pilot.press("down", "enter")
            await app.workers.wait_for_complete()
        else:
            await pilot.press("tab")
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        browser = app.screen
        rows = browser.query_one("#detail-tracks", OptionList)
        assert browser.focused is rows
        await pilot.press("1", "2", "3", "4")
        assert browser.focused is rows and rows.highlighted == 0
        assert browser.search.has_class("show-detail")
        assert browser.query_one(Tabs).active == "track"
    assert requests == [("query", SearchCategory.TRACK)]
