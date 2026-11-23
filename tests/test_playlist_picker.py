import asyncio
import json
from time import time

import httpx
import pytest
from textual.widgets import Input, OptionList, Static

from spoti_cli.app import SpotiApp
from spoti_cli.playback import LivePlayback
from spoti_cli.screens.browser import Browser
from spoti_cli.screens.playlist_picker import PlaylistPicker
from spoti_cli.spotify.auth import (
    PLAYLIST_EDIT_SCOPES,
    SCOPE,
    SpotifyAuth,
    Tokens,
    TokenStore,
)
from spoti_cli.spotify.client import SpotifyClient
from spoti_cli.spotify.search import (
    ContextTrack,
    LibraryPage,
    SearchCategory,
    SearchResult,
    TrackPage,
)

TRACK = SearchResult("Track", "Artist", "spotify:track:abc")
PLAYLIST = SearchResult("Owned Mix", "You", "spotify:playlist:owned")


def playlists(items, next_url=None):
    return httpx.Response(200, json={"items": items, "next": next_url})


def entry(identifier, name, owner="me", collaborative=False):
    return {
        "id": identifier,
        "name": name,
        "owner": {"id": owner},
        "collaborative": collaborative,
    }


@pytest.fixture
def make_client(tmp_path):
    def make(http, scopes=SCOPE):
        store = TokenStore("client-id", tmp_path)
        store.save(Tokens("access", "refresh", time() + 3600, scopes))
        return SpotifyClient(http, SpotifyAuth(http, "client-id", store))

    return make


def browser_app(client, context_tracks=None):
    async def search(query, category):
        if category is SearchCategory.ALBUM:
            return [SearchResult("Album", "Artist", "spotify:album:album")]
        return [TRACK, TRACK]

    async def saved(category, offset):
        return LibraryPage(
            [PLAYLIST] if category is SearchCategory.PLAYLIST else [TRACK], None
        )

    async def tracks(uri, offset):
        return TrackPage([ContextTrack(0, TRACK, 123000)], None)

    return SpotiApp(
        LivePlayback(),
        search,
        context_tracks or tracks,
        saved_items=saved,
        playlist_client=client,
    )


async def select_source(app, pilot, source):
    await pilot.press("ctrl+g")
    screen = app.screen
    assert isinstance(screen, Browser)
    await app.workers.wait_for_complete()
    if source in ("search", "album"):
        screen.query_one(Input).value = "Track"
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        if source == "album":
            await pilot.press("3")
            await app.workers.wait_for_complete()
            await pilot.press("enter")
    elif source == "playlist":
        screen.query_one("#list-playlist", OptionList).focus()
        await pilot.press("enter")
    else:
        sections = screen.query_one("#browser-sections", OptionList)
        sections.focus()
        await pilot.press("end" if source == "recent" else "home", "enter")
    await app.workers.wait_for_complete()
    return screen


@pytest.mark.parametrize("source", ["search", "liked", "recent", "album", "playlist"])
async def test_picker_opens_and_cancels_from_track_lists(make_client, source) -> None:
    def respond(request):
        if request.url.path == "/v1/me":
            return httpx.Response(200, json={"id": "me"})
        assert request.method == "GET" and request.url.path == "/v1/me/playlists"
        return playlists([entry("owned", "Owned Mix")])

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        app = browser_app(make_client(http))
        async with app.run_test() as pilot:
            browser = await select_source(app, pilot, source)
            rows = browser.focused
            assert isinstance(rows, OptionList)
            selected = rows.highlighted
            await pilot.press("a")
            await app.workers.wait_for_complete()
            assert isinstance(app.screen, PlaylistPicker)
            assert (
                app.screen.query_one("#playlist-picker-panel").border_title
                == "Add to playlist"
            )
            await pilot.press("escape")
            assert app.screen is browser and browser.focused is rows
            assert rows.highlighted == selected


async def test_picker_paginates_filters_and_submits_once(make_client) -> None:
    submitted = asyncio.Event()
    release = asyncio.Event()
    posts = []
    offsets = []

    async def respond(request):
        path = request.url.path
        if path == "/v1/me":
            return httpx.Response(200, json={"id": "me"})
        if path == "/v1/me/playlists":
            offset = request.url.params["offset"]
            offsets.append(offset)
            if offset == "0":
                return playlists(
                    [entry("followed", "Followed", "other")],
                    "https://api.spotify.com/v1/me/playlists?offset=20",
                )
            return playlists(
                [
                    entry("owned", "Owned mix"),
                    entry("collab", "Collaborative mix", "other", True),
                    entry("denied", "Denied", "other", True),
                    entry("other", "Alternative mix"),
                ]
            )
        if request.method == "GET":
            assert request.url.params["limit"] == "1"
            if path == "/v1/playlists/denied/items":
                return httpx.Response(403)
            assert path == "/v1/playlists/collab/items"
            return playlists([])
        assert request.method == "POST" and path == "/v1/playlists/collab/items"
        posts.append(json.loads(request.content))
        submitted.set()
        await release.wait()
        return httpx.Response(201, json={"snapshot_id": "new"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        app = browser_app(make_client(http))
        async with app.run_test() as pilot:
            browser = await select_source(app, pilot, "search")
            await pilot.press("down", "a")
            original = browser.query_one("#search-results", OptionList)
            await app.workers.wait_for_complete()
            picker = app.screen
            choices = picker.query_one(OptionList)
            assert [str(option.prompt).strip() for option in choices.options] == [
                "Owned mix",
                "Collaborative mix",
                "Alternative mix",
            ]
            assert choices.render_line(0).text.startswith("> Owned mix")
            picker.query_one(Input).value = "owned"
            await pilot.pause()
            assert choices.option_count == 1
            picker.query_one(Input).value = "MiX"
            await pilot.press("down", "down")
            assert choices.highlighted == 1
            await pilot.press("enter", "enter", "enter")
            await asyncio.wait_for(submitted.wait(), timeout=1)
            assert posts == [{"uris": ["spotify:track:abc"]}]
            release.set()
            await app.workers.wait_for_complete()
            assert (
                app.screen is browser
                and browser.focused is original
                and original.highlighted == 1
            )
    assert offsets == ["0", "20"]


async def test_successful_add_refreshes_the_open_destination(make_client) -> None:
    offsets = []

    def respond(request):
        if request.url.path == "/v1/me":
            return httpx.Response(200, json={"id": "me"})
        if request.url.path == "/v1/me/playlists":
            return playlists([entry("owned", "Owned Mix")])
        assert (
            request.method == "POST" and request.url.path == "/v1/playlists/owned/items"
        )
        return httpx.Response(201)

    async def tracks(uri, offset):
        assert uri == PLAYLIST.uri
        offsets.append(offset)
        return TrackPage([ContextTrack(offset, TRACK)], None, offset + 1)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        app = browser_app(make_client(http), tracks)
        async with app.run_test() as pilot:
            browser = await select_source(app, pilot, "playlist")
            await pilot.press("a")
            await app.workers.wait_for_complete()
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            assert app.screen is browser
            rows = browser.query_one("#detail-tracks", OptionList)
            assert (
                rows.option_count == 2
                and rows.highlighted == 0
                and browser.focused is rows
            )
    assert offsets == [0, 1]


@pytest.mark.parametrize(
    "failure, message",
    [
        (403, "denied editing"),
        (404, "unavailable"),
        (429, "rate limited"),
        (500, "could not confirm"),
    ],
)
async def test_picker_reports_write_errors(make_client, failure, message) -> None:
    posts = []

    def respond(request):
        if request.url.path == "/v1/me":
            return httpx.Response(200, json={"id": "me"})
        if request.method == "GET":
            return playlists([entry("owned", "Owned Mix")])
        posts.append(request)
        return httpx.Response(failure, headers={"Retry-After": "5"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        app = browser_app(make_client(http))
        async with app.run_test() as pilot:
            await select_source(app, pilot, "liked")
            await pilot.press("a")
            await app.workers.wait_for_complete()
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            picker = app.screen
            assert isinstance(picker, PlaylistPicker)
            assert message in str(
                picker.query_one("#playlist-picker-status", Static).render()
            )
            if failure == 500:
                await pilot.press("enter")
                assert len(posts) == 1


async def test_picker_missing_edit_permission_prompts_reauthorization(
    make_client,
) -> None:
    def respond(request):
        pytest.fail(f"Unexpected HTTP request: {request.url}")

    scopes = " ".join(
        scope for scope in SCOPE.split() if scope not in PLAYLIST_EDIT_SCOPES
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        app = browser_app(make_client(http, scopes))
        async with app.run_test() as pilot:
            await select_source(app, pilot, "liked")
            await pilot.press("a")
            await app.workers.wait_for_complete()
            assert "permission to edit playlists" in str(
                app.screen.query_one("#playlist-picker-status", Static).render()
            )
            assert app.playback.needs_sign_in
