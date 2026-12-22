import asyncio
import json
from time import time
from urllib.parse import parse_qs

import httpx
import pytest
from textual.color import Color
from textual.widgets import OptionList, Static

from spoti_cli.app import SpotiApp
from spoti_cli.playback import LivePlayback
from spoti_cli.screens.browser import Browser
from spoti_cli.screens.now_playing import NowPlaying
from spoti_cli.screens.track_list import TrackList
from spoti_cli.spotify import auth as auth_module
from spoti_cli.spotify.auth import LIBRARY_SCOPE, SCOPE, SpotifyAuth, Tokens, TokenStore
from spoti_cli.spotify.client import SpotifyClient
from spoti_cli.spotify.errors import SpotifyError
from spoti_cli.spotify.search import (
    ContextTrack,
    LibraryPage,
    SearchCategory,
    SearchResult,
    TrackPage,
)
from spoti_cli.theme import GOLD


def track(name: str, key: str, **fields) -> dict:
    return {
        "name": name,
        "uri": f"spotify:track:{key}",
        "artists": [{"name": "Artist"}],
        "album": {"name": "Example Album"},
        "duration_ms": 120000,
        **fields,
    }


async def test_library_tabs_pagination_playback_and_album_history(tmp_path) -> None:
    store = TokenStore("client-id", tmp_path)
    store.save(Tokens("access", "refresh", time() + 3600, SCOPE))
    picked = track("Picked", "picked")
    album_track = track("Inside Album", "inside")
    current = track("Before", "before")
    requests = []
    commands = []

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal current
        path = request.url.path
        if path == "/v1/me/playlists":
            return httpx.Response(200, json={"items": [], "next": None})
        if path == "/v1/me/tracks":
            offset = request.url.params["offset"]
            assert request.url.params["limit"] == "20"
            requests.append(("tracks", offset))
            items = (
                [
                    track("First", "first"),
                    track("Blocked", "blocked", is_playable=False),
                ]
                if offset == "0"
                else [picked]
            )
            next_url = (
                "https://api.spotify.com/v1/me/tracks?offset=20"
                if offset == "0"
                else None
            )
            return httpx.Response(
                200,
                json={"items": [{"track": item} for item in items], "next": next_url},
            )
        if path == "/v1/me/albums":
            requests.append(("albums", request.url.params["offset"]))
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "album": {
                                "name": "Example Album",
                                "id": "abc",
                                "release_date": "2024-02",
                                "artists": [{"name": "Artist"}],
                            }
                        }
                    ],
                    "next": None,
                },
            )
        if path == "/v1/albums/abc/tracks":
            return httpx.Response(200, json={"items": [album_track], "next": None})
        if path == "/v1/me/player/play":
            command = json.loads(request.content)
            commands.append(command)
            current = picked if "uris" in command else album_track
            return httpx.Response(204)
        assert path == "/v1/me/player"
        return httpx.Response(200, json={"item": current, "is_playing": True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        client = SpotifyClient(http, SpotifyAuth(http, "client-id", store))
        app = SpotiApp(
            LivePlayback(client.get_playback, send=client.send_command),
            context_tracks=client.get_context_tracks,
            saved_items=client.get_saved_items,
        )
        async with app.run_test(size=(60, 20)) as pilot:
            await app.workers.wait_for_complete()
            await pilot.press("tab", "enter")
            await app.workers.wait_for_complete()
            library = app.screen
            assert isinstance(library, Browser)
            rows = library.query_one("#list-track", OptionList)
            labels = library.query_one("#liked-columns", Static).render_line(0).text
            song = rows.render_line(0).text
            assert song.startswith(">  1.") and "First" in song
            # Narrow tables drop the Artist column so the title keeps its room.
            assert "Artist" not in labels and "Artist" not in song
            assert labels.rstrip().endswith("Length")
            assert song.rstrip().endswith("2:00")
            assert rows.get_option_at_index(1).disabled
            await pilot.press("down")
            await app.workers.wait_for_complete()
            await pilot.press("down", "enter")
            await app.workers.wait_for_complete()
            assert (
                rows.render_line(2 - rows.scroll_offset.y).text.startswith(">")
                and "Picked" in rows.render_line(2 - rows.scroll_offset.y).text
            )
            assert "▶ Picked" in str(library.query_one("#mini-player", Static).render())
            await pilot.press("2")
            assert library.focused is rows
            assert library.library.category is SearchCategory.TRACK
            await pilot.press("tab", "tab", "down", "enter")
            await app.workers.wait_for_complete()
            albums = library.query_one("#list-album", OptionList)
            assert (
                str(albums.get_option_at_index(0).prompt)
                == "  Example Album · Artist · 2024"
            )
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            assert app.screen is library
            assert library.search.has_class("show-detail")
            assert app.screen.query_one("#detail-tracks", OptionList).option_count == 1
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            await pilot.press("escape")
            assert app.screen is library
            assert albums.highlighted == 0
            await pilot.press("tab", "tab", "up", "enter")
            assert rows.highlighted == 2
            await pilot.press("escape")
            assert isinstance(app.screen, NowPlaying)

    assert requests == [("tracks", "0"), ("tracks", "20"), ("albums", "0")]
    assert commands == [
        {"uris": ["spotify:track:picked"]},
        {"context_uri": "spotify:album:abc", "offset": {"position": 0}},
    ]


async def test_library_permission_error_refresh_and_empty_states(
    tmp_path, monkeypatch
) -> None:
    store = TokenStore("client-id", tmp_path)
    store.save(
        Tokens(
            "old",
            "refresh",
            time() + 3600,
            " ".join(scope for scope in SCOPE.split() if scope != LIBRARY_SCOPE),
        )
    )
    requests = []

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/me/playlists":
            return httpx.Response(200, json={"items": [], "next": None})
        requests.append(request.url.path)
        if request.url.path == "/api/token":
            if parse_qs(request.content.decode())["grant_type"] == [
                "authorization_code"
            ]:
                return httpx.Response(
                    200,
                    json={
                        "access_token": "permitted",
                        "refresh_token": "refresh",
                        "expires_in": 3600,
                    },
                )
            return httpx.Response(200, json={"access_token": "new", "expires_in": 3600})
        if request.headers["Authorization"] == "Bearer permitted":
            return httpx.Response(401)
        if request.url.path == "/v1/me/tracks":
            return httpx.Response(403)
        return httpx.Response(200, json={"items": [], "next": None})

    async def receive_code(url, state):
        return "code"

    async def fetch():
        return None

    monkeypatch.setattr(auth_module, "receive_code", receive_code)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        auth = SpotifyAuth(http, "client-id", store)
        client = SpotifyClient(http, auth)
        app = SpotiApp(
            LivePlayback(fetch, auth.sign_in), saved_items=client.get_saved_items
        )
        async with app.run_test() as pilot:
            await pilot.press("tab", "enter")
            await app.workers.wait_for_complete()
            status = app.screen.query_one("#status-track", Static)
            assert "then r to authorize" in str(status.render())
            assert app.playback.needs_sign_in
            assert not requests
            await pilot.press("ctrl+g", "r")
            await app.workers.wait_for_complete()
            await pilot.press("ctrl+g")
            await pilot.press("r")
            await app.workers.wait_for_complete()
            assert "denied library access" in str(status.render())
            await pilot.press("down", "enter")
            await app.workers.wait_for_complete()
            assert "No saved albums" in str(
                app.screen.query_one("#status-album", Static).render()
            )
    assert requests == [
        "/api/token",
        "/v1/me/tracks",
        "/api/token",
        "/v1/me/tracks",
        "/v1/me/albums",
    ]


@pytest.mark.parametrize("category", [SearchCategory.ALBUM, SearchCategory.PLAYLIST])
@pytest.mark.parametrize("leave_while_loading", [False, True])
async def test_open_context_once_then_down(
    category: SearchCategory, leave_while_loading: bool
) -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    uri = f"spotify:{category}:example"

    async def saved_items(requested, offset):
        return LibraryPage(
            [SearchResult("Example", "Artist", uri)] if requested is category else [],
            None,
        )

    async def load_tracks(requested, offset):
        assert (requested, offset) == (uri, 0)
        started.set()
        await release.wait()
        return TrackPage(
            [
                ContextTrack(0, SearchResult("First", "Artist", "spotify:track:first")),
                ContextTrack(
                    1, SearchResult("Second", "Artist", "spotify:track:second")
                ),
            ],
            None,
            2,
        )

    app = SpotiApp(LivePlayback(), context_tracks=load_tracks, saved_items=saved_items)
    async with app.run_test() as pilot:
        await pilot.pause()
        await app.workers.wait_for_complete()
        browser = app.screen
        assert isinstance(browser, Browser)
        if category is SearchCategory.ALBUM:
            await pilot.press("tab", "down", "enter")
            await app.workers.wait_for_complete()
            assert browser.focused is browser.query_one("#list-album")
        else:
            await pilot.press("tab", "tab")
            assert browser.focused is browser.query_one("#list-playlist")

        await pilot.press("enter")
        await asyncio.wait_for(started.wait(), 2)
        tracks = browser.query_one("#detail-tracks", OptionList)
        assert tracks.option_count == 0
        assert browser.focused is browser.query_one("#detail-info")
        if leave_while_loading:
            await pilot.press("tab")
            assert browser.focused is browser.query_one("#search-query")

        release.set()
        await app.workers.wait_for_complete()
        await pilot.press("down")
        assert tracks.option_count == 2
        if leave_while_loading:
            assert browser.focused is browser.query_one("#search-query")
            assert tracks.highlighted == 0
            active = "#sidebar-search"
        else:
            assert browser.focused is tracks
            assert tracks.highlighted == 1
            active = "#browser-content"

        green = Color.parse(GOLD)
        assert [
            section
            for section in (
                "#sidebar-search",
                "#sidebar-library",
                "#sidebar-playlists",
                "#browser-content",
            )
            if browser.query_one(section).styles.border_top[1] == green
        ] == [active]


@pytest.mark.parametrize(
    ("category", "selection", "leave_while_loading"),
    [
        (SearchCategory.ALBUM, "down", False),
        (SearchCategory.TRACK, "home", False),
        (SearchCategory.RECENT, "end", False),
        (SearchCategory.ALBUM, "down", True),
    ],
)
async def test_open_library_list_once_then_down(
    category: SearchCategory, selection: str, leave_while_loading: bool
) -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    kind = "album" if category is SearchCategory.ALBUM else "track"

    async def saved_items(requested, offset):
        if requested is not category:
            return LibraryPage([], None)
        assert offset == 0
        started.set()
        await release.wait()
        return LibraryPage(
            [
                SearchResult("First", "Artist", f"spotify:{kind}:first"),
                SearchResult("Second", "Artist", f"spotify:{kind}:second"),
            ],
            None,
        )

    app = SpotiApp(LivePlayback(), saved_items=saved_items)
    async with app.run_test() as pilot:
        await pilot.press("tab", selection, "enter")
        await asyncio.wait_for(started.wait(), 2)
        browser = app.screen
        assert isinstance(browser, Browser)
        rows = browser.query_one(f"#list-{category}", OptionList)
        assert rows.option_count == 0

        if leave_while_loading:
            await pilot.press("tab")
            assert browser.focused is browser.query_one("#list-playlist")

        release.set()
        await app.workers.wait_for_complete()
        await pilot.press("down")
        assert rows.option_count == 2
        if leave_while_loading:
            assert browser.focused is browser.query_one("#list-playlist")
            assert rows.highlighted == 0
            active = "#sidebar-playlists"
        else:
            assert browser.focused is rows
            assert rows.highlighted == 1
            active = "#browser-content"
        assert [widget.id for widget in browser.query(".active-section")] == [
            active[1:]
        ]
        assert browser.query_one(active).styles.border_top[1] == Color.parse(GOLD)


async def open_section(pilot, selection: str) -> None:
    pilot.app.screen.query_one("#browser-sections", OptionList).focus()
    await pilot.press("home", *["down"] * selection.count("v"), "enter")
    await pilot.pause()


async def test_recently_played_reloads_each_time_it_opens() -> None:
    plays = ["first"]
    fail = False

    async def saved_items(category, offset):
        if category is not SearchCategory.RECENT:
            return LibraryPage([], None)
        assert offset == 0
        if fail:
            raise SpotifyError("Offline.")
        return LibraryPage(
            [SearchResult(name, "Artist", f"spotify:track:{name}") for name in plays],
            None,
        )

    app = SpotiApp(LivePlayback(), saved_items=saved_items)
    async with app.run_test() as pilot:
        await open_section(pilot, "vv")
        await app.workers.wait_for_complete()
        rows = app.screen.query_one("#list-recent", TrackList)
        assert [track.result.name for track in rows.tracks] == ["first"]

        plays.insert(0, "second")
        await open_section(pilot, "")
        await open_section(pilot, "vv")
        await app.workers.wait_for_complete()
        assert [track.result.name for track in rows.tracks] == ["second", "first"]
        assert rows.highlighted == 1

        fail = True
        await open_section(pilot, "")
        await open_section(pilot, "vv")
        await app.workers.wait_for_complete()
        assert [track.result.name for track in rows.tracks] == ["second", "first"]
        status = app.screen.query_one("#status-recent", Static)
        assert "Offline. [r] Retry" in str(status.render())

        fail = False
        plays.insert(0, "third")
        await pilot.press("r")
        await app.workers.wait_for_complete()
        assert [track.result.name for track in rows.tracks][0] == "third"


async def test_liked_songs_load_after_a_change_discards_the_first_page() -> None:
    started, release = asyncio.Event(), asyncio.Event()

    async def saved_items(category, offset):
        if category is not SearchCategory.TRACK:
            return LibraryPage([], None)
        started.set()
        await release.wait()
        return LibraryPage(
            [
                SearchResult("Kept", "Artist", "spotify:track:kept"),
                SearchResult("Removed", "Artist", "spotify:track:removed"),
            ],
            None,
        )

    app = SpotiApp(LivePlayback(), saved_items=saved_items)
    async with app.run_test() as pilot:
        await open_section(pilot, "")
        await asyncio.wait_for(started.wait(), 2)
        library = app.screen.library
        library.saved_item_changed(SearchCategory.TRACK, "spotify:track:removed", False)
        await open_section(pilot, "v")
        release.set()
        await app.workers.wait_for_complete()

        await open_section(pilot, "")
        await app.workers.wait_for_complete()
        rows = app.screen.query_one("#list-track", TrackList)
        assert [track.result.name for track in rows.tracks] == ["Kept"]


@pytest.mark.parametrize("menu", [False, True])
async def test_liked_songs_keep_playing_from_the_selected_song(tmp_path, menu) -> None:
    store = TokenStore("client-id", tmp_path)
    store.save(Tokens("access", "refresh", time() + 3600, SCOPE))
    names = ["zero", "one", "blocked", *(f"song{number}" for number in range(120))]
    commands = []

    async def saved_items(category, offset):
        if category is SearchCategory.PLAYLIST:
            return LibraryPage([], None)
        return LibraryPage(
            [
                SearchResult(
                    name,
                    "Artist",
                    None if name == "blocked" else f"spotify:track:{name}",
                )
                for name in names
            ],
            None,
        )

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/me/player/play":
            commands.append(json.loads(request.content))
            return httpx.Response(204)
        assert request.url.path == "/v1/me/player"
        return httpx.Response(
            200, json={"item": track("one", "one"), "is_playing": True}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        client = SpotifyClient(http, SpotifyAuth(http, "client-id", store))
        app = SpotiApp(
            LivePlayback(client.get_playback, send=client.send_command),
            saved_items=saved_items,
        )
        async with app.run_test() as pilot:
            for selection in ("", "vv"):
                await open_section(pilot, selection)
                await app.workers.wait_for_complete()
                await pilot.press("home", "down")
                if menu:
                    await pilot.press("x")
                    await app.workers.wait_for_complete()
                await pilot.press("enter")
                await app.workers.wait_for_complete()

    expected = ["one", *(f"song{number}" for number in range(99))]
    assert commands == [
        {
            "uris": [f"spotify:track:{name}" for name in expected],
            "offset": {"position": 0},
        },
        {"uris": ["spotify:track:one"]},  # Recently Played plays only the pick.
    ]


@pytest.mark.parametrize(
    "category", [SearchCategory.TRACK, SearchCategory.ALBUM, SearchCategory.PLAYLIST]
)
async def test_r_refreshes_the_open_list(category) -> None:
    names = ["removed here", "removed elsewhere", "kept"]

    def uri(name):
        return f"spotify:{category}:{name.replace(' ', '')}"

    async def saved_items(requested, offset):
        if requested is not category:
            return LibraryPage([], None)
        return LibraryPage([SearchResult(name, "", uri(name)) for name in names], None)

    app = SpotiApp(LivePlayback(), saved_items=saved_items)
    async with app.run_test() as pilot:
        await app.workers.wait_for_complete()
        library = app.screen.library
        rows = library.rows(category)
        if category is SearchCategory.PLAYLIST:
            rows.focus()
            library.remove_playlist(uri("removed here"))
        else:
            await open_section(pilot, "v" if category is SearchCategory.ALBUM else "")
            await app.workers.wait_for_complete()
            rows.focus()
            library.saved_item_changed(category, uri("removed here"), False)
        await pilot.pause()
        assert rows.option_count == 2

        # Another app adds one item back, removes one, and adds a new one.
        names[:] = ["new", "removed here", "kept"]
        await pilot.press("r")
        await app.workers.wait_for_complete()
        assert [item.name for item in library._items[category]] == names
        assert rows.option_count == 3
        assert app.screen.focused is rows
