import asyncio
from time import time

import httpx
import pytest
from textual.widgets import Input, OptionList

from spoti_cli.app import SpotiApp
from spoti_cli.playback import LivePlayback, PlaybackSnapshot, Track
from spoti_cli.screens import saved_status
from spoti_cli.screens.browser import Browser
from spoti_cli.screens.track_list import PLAYING_STYLE
from spoti_cli.spotify.auth import (
    LIBRARY_MODIFY_SCOPE,
    SCOPE,
    SpotifyAuth,
    Tokens,
    TokenStore,
)
from spoti_cli.spotify.client import SpotifyClient
from spoti_cli.spotify.search import (
    ContextTrack,
    LibraryPage,
    ReleasePage,
    SearchCategory,
    SearchResult,
    TrackPage,
)

SONG = SearchResult("Example Song", "Artist", "spotify:track:example")
ALBUM = SearchResult("Example Album", "Artist", "spotify:album:example")
ARTIST = SearchResult("Example Artist", uri="spotify:artist:example")
OTHER_ALBUM = SearchResult("Other Album", "Artist", "spotify:album:other")
PLAYLIST = SearchResult("Example Playlist", "Owner", "spotify:playlist:example")


def make_app(tmp_path, http, saved, *, scopes=SCOPE):
    store = TokenStore("client-id", tmp_path)
    store.save(Tokens("access", "refresh", time() + 3600, scopes))
    client = SpotifyClient(http, SpotifyAuth(http, "client-id", store))

    async def search(query, category):
        return [
            {SearchCategory.ALBUM: ALBUM, SearchCategory.ARTIST: ARTIST}.get(
                category, SONG
            )
        ]

    async def releases(uri, group, offset):
        return ReleasePage([ALBUM], None)

    async def browse(uri, offset):
        return TrackPage([ContextTrack(0, SONG, 120000)], None, 1)

    async def library(category, offset):
        entries = {
            SearchCategory.TRACK: [SONG] if SONG.uri in saved else [],
            SearchCategory.ALBUM: ([ALBUM] if ALBUM.uri in saved else [])
            + [OTHER_ALBUM],
            SearchCategory.PLAYLIST: [PLAYLIST],
            SearchCategory.RECENT: [SONG],
        }.get(category, [])
        return LibraryPage(entries, None)

    async def playback():
        return PlaybackSnapshot(Track(SONG.name, "Artist", 120, uri=SONG.uri), 0, True)

    async def reject_playback(*args):
        pytest.fail("Liking songs must leave playback alone")

    return SpotiApp(
        LivePlayback(playback, send=reject_playback),
        search,
        browse,
        artist_releases=releases,
        saved_items=library,
        likes_client=client,
    )


async def open_track_rows(app, pilot, source):
    await pilot.pause()
    await app.workers.wait_for_complete()
    browser = app.screen
    assert isinstance(browser, Browser)

    if source in ("search", "album"):
        browser.query_one("#search-query", Input).value = "example"
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        if source == "album":
            await pilot.press("3")
            await app.workers.wait_for_complete()
            browser.query_one("#search-results", OptionList).focus()
            await pilot.press("enter")
        rows_id = "detail-tracks" if source == "album" else "search-results"
    elif source == "playlist":
        await pilot.press("tab", "tab", "enter")
        rows_id = "detail-tracks"
    else:
        await pilot.press("tab", "end" if source == "recent" else "home", "enter")
        rows_id = "list-recent" if source == "recent" else "list-track"

    await app.workers.wait_for_complete()
    rows = browser.query_one(f"#{rows_id}", OptionList)
    assert rows.option_count == 1
    rows.focus()
    await pilot.pause(0.3)
    await app.workers.wait_for_complete()
    return browser, rows


@pytest.mark.parametrize("source", ["album", "playlist", "recent"])
async def test_like_uses_selected_track_without_rendering_hearts(tmp_path, source):
    saved = {SONG.uri} if source == "playlist" else set()
    requests = []

    def handler(request):
        requests.append((request.method, request.url.path))
        assert request.url.params["uris"] == SONG.uri
        if request.method == "GET":
            assert request.url.path == "/v1/me/library/contains"
            return httpx.Response(200, json=[SONG.uri in saved])
        assert request.url.path == "/v1/me/library"
        if request.method == "PUT":
            saved.add(SONG.uri)
        else:
            assert request.method == "DELETE"
            saved.remove(SONG.uri)
        return httpx.Response(200)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        app = make_app(tmp_path, http, saved)
        async with app.run_test() as pilot:
            _, rows = await open_track_rows(app, pilot, source)
            before = rows.render_line(0).text
            assert before.startswith(">") and "Example Song" in before
            assert "♥" not in before and "♡" not in before
            assert requests == []
            await pilot.press("f")
            await app.workers.wait_for_complete()
            assert rows.render_line(0).text[6:] == before[6:]
            assert any(
                segment.style and segment.style.color == PLAYING_STYLE.color
                for segment in rows.render_line(0)
            )
    assert requests == [
        ("GET", "/v1/me/library/contains"),
        ("DELETE" if source == "playlist" else "PUT", "/v1/me/library"),
    ]


async def test_like_syncs_with_liked_songs_and_ignores_rapid_presses(tmp_path):
    saved = set()
    writes = []
    started = asyncio.Event()
    release = asyncio.Event()

    async def handler(request):
        assert request.url.params["uris"] == SONG.uri
        if request.method == "GET":
            return httpx.Response(200, json=[SONG.uri in saved])
        writes.append(request.method)
        if request.method == "PUT":
            started.set()
            await release.wait()
            saved.add(SONG.uri)
        else:
            assert request.method == "DELETE"
            saved.remove(SONG.uri)
        return httpx.Response(200)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        app = make_app(tmp_path, http, saved)
        async with app.run_test(notifications=True) as pilot:
            browser, results = await open_track_rows(app, pilot, "search")
            await pilot.press("shift+tab", "shift+tab", "enter")
            await app.workers.wait_for_complete()
            liked = browser.query_one("#list-track", OptionList)
            assert liked.option_count == 0
            await pilot.press("slash", "enter")
            await app.workers.wait_for_complete()
            results.focus()
            await pilot.press("f")
            await asyncio.wait_for(started.wait(), timeout=2)
            await pilot.press("f", "f")
            assert writes == ["PUT"]
            assert (
                results.render_line(0).text.startswith(">")
                and "Example Song" in results.render_line(0).text
            )
            release.set()
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert (
                results.render_line(0).text.startswith(">")
                and "Example Song" in results.render_line(0).text
            )
            assert "Saved to Liked Songs" in str(browser.query_one("Toast").render())

            await pilot.press("shift+tab", "shift+tab", "enter")
            await app.workers.wait_for_complete()
            assert liked.option_count == 1
            assert (
                liked.render_line(0).text.startswith(">")
                and "Example Song" in liked.render_line(0).text
            )
            liked.focus()
            await pilot.pause(0.3)
            await pilot.press("f")
            await app.workers.wait_for_complete()
            assert liked.option_count == 0
            assert browser.focused is browser.query_one("#browser-sections")
            result_line = results.render_line(0).text
            assert result_line.startswith(" ") and result_line[6:].startswith(
                "Example Song"
            )
            assert writes == ["PUT", "DELETE"]
            await pilot.pause()
            assert any(
                "Removed from Liked Songs" in str(toast.render())
                for toast in browser.query("Toast")
            )


@pytest.mark.parametrize("missing_scope", [False, True])
async def test_like_failure_and_input_receives_f(tmp_path, missing_scope):
    writes = []

    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, json=[False])
        writes.append(request.method)
        return httpx.Response(403)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        scopes = (
            " ".join(scope for scope in SCOPE.split() if scope != LIBRARY_MODIFY_SCOPE)
            if missing_scope
            else SCOPE
        )
        app = make_app(tmp_path, http, set(), scopes=scopes)
        async with app.run_test(notifications=True) as pilot:
            browser, rows = await open_track_rows(app, pilot, "search")
            await pilot.press("f")
            await app.workers.wait_for_complete()
            await pilot.pause()
            message = str(browser.query_one("Toast").render())
            assert ("authorize" if missing_scope else "denied") in message
            assert (
                rows.render_line(0).text.startswith(">")
                and "Example Song" in rows.render_line(0).text
            )
            await pilot.press("slash", "f")
            assert browser.focused is browser.query_one("#search-query", Input)
            assert browser.focused.value == "f"
    assert writes == ([] if missing_scope else ["PUT"])


async def open_album_source(app, pilot, source):
    await pilot.pause()
    browser = app.screen
    if source == "library":
        await pilot.press("tab", "down", "enter")
    else:
        await pilot.press("tab", "2" if source == "artist" else "3", "slash")
        browser.query_one("#search-query", Input).value = "example"
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        if source == "artist":
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            browser.query_one("#artist-releases", OptionList).focus()
            await pilot.pause()
    await app.workers.wait_for_complete()
    await pilot.pause()
    return browser


@pytest.mark.parametrize("source", ["search", "artist", "library"])
async def test_album_toggle_from_browser_views(tmp_path, source):
    saved = {ALBUM.uri} if source != "search" else set()
    requests = []

    def handler(request):
        assert request.url.params["uris"] == ALBUM.uri
        requests.append((request.method, request.url.path))
        if request.method == "GET":
            return httpx.Response(200, json=[ALBUM.uri in saved])
        if request.method == "PUT":
            saved.add(ALBUM.uri)
        else:
            assert request.method == "DELETE"
            saved.remove(ALBUM.uri)
        return httpx.Response(200)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        app = make_app(tmp_path, http, saved)
        async with app.run_test(notifications=True) as pilot:
            browser = await open_album_source(app, pilot, source)
            await pilot.press("f")
            await app.workers.wait_for_complete()
            await pilot.pause()
            toast = str(browser.query_one("Toast").render())
            assert (
                "Album saved to Library"
                if source == "search"
                else "Album removed from Library"
            ) in toast
            if source == "library":
                rows = browser.query_one("#list-album", OptionList)
                assert rows.option_count == 1 and rows.highlighted == 0
                assert "Other Album" in str(rows.get_option_at_index(0).prompt)
                assert browser.focused is rows
    assert requests == [
        ("GET", "/v1/me/library/contains"),
        ("PUT" if source == "search" else "DELETE", "/v1/me/library"),
    ]


async def test_album_header_and_track_actions_are_distinct_and_deduplicated(tmp_path):
    started = asyncio.Event()
    release = asyncio.Event()
    saved = set()
    requests = []

    async def handler(request):
        uri = request.url.params["uris"]
        requests.append((request.method, uri))
        if request.method == "GET":
            return httpx.Response(200, json=[uri in saved])
        if uri == ALBUM.uri and request.method == "PUT":
            started.set()
            await release.wait()
        if request.method == "PUT":
            saved.add(uri)
        else:
            saved.remove(uri)
        return httpx.Response(200)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        app = make_app(tmp_path, http, saved)
        async with app.run_test() as pilot:
            browser = await open_album_source(app, pilot, "search")
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            assert browser.focused is browser.query_one("#detail-tracks")
            await pilot.press("f")
            await app.workers.wait_for_complete()
            await pilot.press("up")
            assert browser.focused is browser.query_one("#detail-info")
            await pilot.press("f")
            await asyncio.wait_for(started.wait(), 2)
            await pilot.press("f", "f")
            release.set()
            await app.workers.wait_for_complete()
            await pilot.press("shift+tab", "shift+tab", "down", "enter")
            await app.workers.wait_for_complete()
            rows = browser.query_one("#list-album", OptionList)
            assert browser.focused is rows
            assert "Example Album" in str(rows.get_option_at_index(0).prompt)
            await pilot.pause(0.3)
            await pilot.press("f")
            await app.workers.wait_for_complete()
            assert rows.option_count == 1
            assert SONG.uri in saved
    assert requests == [
        ("GET", SONG.uri),
        ("PUT", SONG.uri),
        ("GET", ALBUM.uri),
        ("PUT", ALBUM.uri),
        ("DELETE", ALBUM.uri),
    ]


@pytest.mark.parametrize("failure", ["permission", "bad request", "rate limit"])
async def test_album_toggle_failure_keeps_saved_album_and_protects_input(
    tmp_path, failure
):
    saved = {ALBUM.uri}
    writes = []

    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, json=[True])
        writes.append(request.method)
        return httpx.Response(
            429 if failure == "rate limit" else 400, headers={"Retry-After": "2"}
        )

    scopes = (
        " ".join(scope for scope in SCOPE.split() if scope != LIBRARY_MODIFY_SCOPE)
        if failure == "permission"
        else SCOPE
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        app = make_app(tmp_path, http, saved, scopes=scopes)
        async with app.run_test(notifications=True) as pilot:
            browser = await open_album_source(app, pilot, "library")
            await pilot.press("f")
            await app.workers.wait_for_complete()
            await pilot.pause()
            expected = {
                "permission": "authorize",
                "bad request": "(400)",
                "rate limit": "rate limit",
            }
            assert expected[failure] in str(browser.query_one("Toast").render())
            assert browser.query_one("#list-album", OptionList).option_count == 2
            await pilot.press("slash", "f")
            assert browser.focused is browser.query_one("#search-query")
            assert browser.focused.value == "f"
    assert writes == ([] if failure == "permission" else ["DELETE"])


async def test_like_notices_changes_made_in_another_app(tmp_path, monkeypatch):
    saved = set()
    writes = []

    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, json=[SONG.uri in saved])
        writes.append(request.method)
        (saved.add if request.method == "PUT" else saved.discard)(SONG.uri)
        return httpx.Response(200)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        app = make_app(tmp_path, http, saved)
        async with app.run_test() as pilot:
            await open_track_rows(app, pilot, "search")
            await pilot.press("f")
            await app.workers.wait_for_complete()
            saved.clear()  # Unliked on another device.
            later = saved_status.monotonic() + saved_status.MAX_AGE + 1
            monkeypatch.setattr(saved_status, "monotonic", lambda: later)
            await pilot.press("f")
            await app.workers.wait_for_complete()
    assert writes == ["PUT", "PUT"]
    assert saved == {SONG.uri}
