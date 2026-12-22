import asyncio
import json
from time import time

import httpx
import pytest
from textual.color import Color
from textual.widgets import Input, OptionList, Static
from textual.widgets._toast import Toast

from spoti_cli.app import SpotiApp
from spoti_cli.playback import LivePlayback
from spoti_cli.screens.browser import Browser
from spoti_cli.screens.context_menu import ContextMenu
from spoti_cli.screens.create_playlist import CreatePlaylist
from spoti_cli.screens.playlist_picker import PlaylistPicker
from spoti_cli.screens.remove_track import RemovePlaylist, RemoveTrack
from spoti_cli.screens.track_list import TrackList
from spoti_cli.spotify.auth import (
    PLAYLIST_EDIT_SCOPES,
    SCOPE,
    SpotifyAuth,
    Tokens,
    TokenStore,
)
from spoti_cli.spotify.client import SpotifyClient
from spoti_cli.spotify.errors import PlaylistAccessDenied, SpotifyError
from spoti_cli.spotify.search import (
    ContextTrack,
    LibraryPage,
    SearchCategory,
    SearchResult,
    TrackPage,
    parse_result,
)
from spoti_cli.theme import BORDER_MUTED, GOLD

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
    await pilot.pause()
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
    if source in ("album", "playlist"):
        screen.query_one("#detail-tracks", TrackList).focus()
        await pilot.pause()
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
            panel = app.screen.query_one("#playlist-picker-panel")
            assert panel.border_title == "Add to playlist"
            assert panel.styles.border_top == ("round", Color.parse(GOLD))
            assert panel.styles.border_title_color == Color.parse(GOLD)
            content = browser.query_one("#browser-content")
            assert content.styles.border_top[1] == Color.parse(BORDER_MUTED)
            await pilot.press("escape")
            assert app.screen is browser and browser.focused is rows
            assert rows.highlighted == selected
            assert content.styles.border_top[1] == Color.parse(GOLD)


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


@pytest.mark.parametrize("name", ["lofi [/beats]", "Mix [chill]"])
async def test_added_message_shows_brackets_in_playlist_names(
    make_client, name
) -> None:
    def respond(request):
        if request.method == "POST":
            return httpx.Response(201, json={"snapshot_id": "new"})
        if request.url.path == "/v1/me":
            return httpx.Response(200, json={"id": "me"})
        return playlists([entry("owned", name)])

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        app = SpotiApp()
        async with app.run_test(notifications=True) as pilot:
            app.push_screen(PlaylistPicker(make_client(http), TRACK.uri))
            await pilot.pause()
            await app.workers.wait_for_complete()
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            await pilot.pause()
            toast = app.screen.query_one(Toast)
            assert str(toast.render()) == f"Added to {name}."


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


def removal_api(request, *, snapshot="original", items=("abc", "other")):
    if request.url.path == "/v1/me":
        return httpx.Response(200, json={"id": "me"})
    if request.url.path == "/v1/playlists/owned":
        return httpx.Response(
            200, json={"snapshot_id": snapshot, "owner": {"id": "me"}}
        )
    assert request.url.path == "/v1/playlists/owned/items"
    return httpx.Response(
        200,
        json={
            "items": [{"item": {"uri": f"spotify:track:{item}"}} for item in items],
            "total": len(items),
            "next": None,
        },
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario", ["success", "cancel", "duplicate", "changed", "forbidden", "timeout"]
)
async def test_remove_playlist_track(make_client, scenario):
    writes = []
    started = asyncio.Event()
    release = asyncio.Event()
    snapshot = "original"

    async def handler(request):
        if request.method == "DELETE":
            writes.append(json.loads(request.content))
            started.set()
            await release.wait()
            if scenario == "timeout":
                raise httpx.ReadTimeout("Timed out", request=request)
            return httpx.Response(403 if scenario == "forbidden" else 200)
        return removal_api(
            request,
            snapshot=snapshot,
            items=("abc", "abc") if scenario == "duplicate" else ("abc", "other"),
        )

    async def tracks(uri, offset):
        other = (
            TRACK
            if scenario == "duplicate"
            else SearchResult("Other", "Artist", "spotify:track:other")
        )
        return TrackPage(
            [ContextTrack(0, TRACK, 1000), ContextTrack(1, other, 1000)], None, 2
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        app = browser_app(make_client(http), tracks)
        async with app.run_test() as pilot:
            browser = await select_source(app, pilot, "playlist")
            rows = browser.query_one("#detail-tracks", TrackList)
            await pilot.press("d", "d")
            await app.workers.wait_for_complete()
            assert isinstance(app.screen, RemoveTrack)
            if scenario == "cancel":
                dialog = app.screen.query_one("#remove-dialog")
                assert dialog.styles.border_top == ("round", Color.parse(GOLD))
                assert dialog.styles.border_title_color == Color.parse(GOLD)
                await pilot.press("escape")
            else:
                if scenario == "changed":
                    snapshot = "changed"
                await pilot.press("enter")
                if scenario in ("success", "forbidden", "timeout"):
                    await asyncio.wait_for(started.wait(), timeout=2)
                    await pilot.press("enter", "enter", "escape")
                    assert isinstance(app.screen, RemoveTrack)
                    assert writes == [
                        {"items": [{"uri": TRACK.uri}], "snapshot_id": "original"}
                    ]
                release.set()
                await app.workers.wait_for_complete()
                if scenario != "success":
                    assert isinstance(app.screen, RemoveTrack)
                    status = str(
                        app.screen.query_one("#remove-status", Static).render()
                    )
                    assert {
                        "duplicate": "duplicate track",
                        "changed": "playlist changed",
                        "forbidden": "denied editing",
                        "timeout": "could not confirm",
                    }[scenario] in status
                    await pilot.press("escape")
            await pilot.pause()
            assert app.screen is browser
            assert browser.focused is rows
            assert rows.highlighted == 0
            assert rows.scroll_y == 0
            assert rows.tracks[0].position == 0
            assert len(rows.tracks) == (1 if scenario == "success" else 2)
            if scenario in ("cancel", "duplicate", "changed"):
                assert writes == []


@pytest.mark.asyncio
async def test_removal_preserves_nonzero_scroll(make_client):
    identifiers = tuple(f"id{i}" for i in range(40))

    async def handler(request):
        if request.method == "DELETE":
            assert json.loads(request.content)["items"] == [
                {"uri": "spotify:track:id24"}
            ]
            return httpx.Response(200, json={"snapshot_id": "new"})
        return removal_api(request, items=identifiers)

    async def tracks(uri, offset):
        return TrackPage(
            [
                ContextTrack(
                    i,
                    SearchResult(f"Song {i}", "Artist", f"spotify:track:{track_id}"),
                    1000,
                )
                for i, track_id in enumerate(identifiers)
            ],
            None,
            len(identifiers),
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        app = browser_app(make_client(http), tracks)
        async with app.run_test(size=(100, 30)) as pilot:
            browser = await select_source(app, pilot, "playlist")
            rows = browser.query_one("#detail-tracks", TrackList)
            rows.highlighted = 24
            await pilot.pause()
            scroll = rows.scroll_y
            assert scroll > 0
            await pilot.press("d")
            await app.workers.wait_for_complete()
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert app.screen is browser
            assert rows.scroll_y == scroll
            assert rows.highlighted == 24
            assert rows.tracks[24].result.name == "Song 25"
            assert rows.tracks[24].position == 24


@pytest.mark.asyncio
@pytest.mark.parametrize("duplicate", [False, True])
async def test_removal_checks_later_pages(make_client, duplicate):
    offsets = []
    writes = []

    def handler(request):
        if request.method == "DELETE":
            writes.append(json.loads(request.content))
            return httpx.Response(200, json={"snapshot_id": "new"})
        if request.url.path.endswith("/items"):
            offset = int(request.url.params["offset"])
            offsets.append(offset)
            if offset == 0:
                return httpx.Response(
                    200,
                    json={
                        "items": [{"item": {"uri": TRACK.uri}}],
                        "next": "https://api.spotify.com/v1/playlists/owned/items?offset=1",
                        "total": 2,
                    },
                )
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "item": {
                                "uri": TRACK.uri if duplicate else "spotify:track:other"
                            }
                        }
                    ],
                    "next": None,
                    "total": 2,
                },
            )
        return removal_api(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = make_client(http)
        if duplicate:
            with pytest.raises(SpotifyError, match="duplicate track"):
                await client.remove_playlist_entry(
                    PLAYLIST.uri, TRACK.uri, 0, "original"
                )
        else:
            assert (
                await client.remove_playlist_entry(
                    PLAYLIST.uri, TRACK.uri, 0, "original"
                )
                == 1
            )
    assert offsets == [0, 1]
    assert len(writes) == (0 if duplicate else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("collaborator", [False, True])
async def test_playlist_removal_checks_edit_access(make_client, collaborator):
    def handler(request):
        assert request.method == "GET"
        if request.url.path == "/v1/playlists/owned":
            return httpx.Response(
                200,
                json={
                    "owner": {"id": "other"},
                    "collaborative": collaborator,
                    "snapshot_id": "original",
                },
            )
        return removal_api(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = make_client(http)
        if collaborator:
            assert await client.playlist_removal_snapshot(PLAYLIST.uri) == "original"
        else:
            with pytest.raises(PlaylistAccessDenied, match="playlists you can edit"):
                await client.playlist_removal_snapshot(PLAYLIST.uri)


async def open_create_dialog(app, pilot):
    await pilot.press("tab", "tab", "c")
    assert isinstance(app.screen, CreatePlaylist)
    return app.screen


async def test_create_playlist_cancel_and_empty_name(make_client):
    def handler(request):
        pytest.fail(f"Unexpected Spotify request: {request.method} {request.url.path}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        app = browser_app(make_client(http))
        async with app.run_test() as pilot:
            await pilot.press("c")
            browser = app.screen
            assert isinstance(browser, Browser)
            field = browser.query_one("#search-query", Input)
            assert field.value == "c"
            await pilot.press("tab", "tab", "c")
            dialog = app.screen
            assert isinstance(dialog, CreatePlaylist)
            name = dialog.query_one("#playlist-name", Input)
            assert dialog.focused is name
            assert dialog.query_one("#create-playlist-dialog").styles.border_top == (
                "round",
                Color.parse(GOLD),
            )
            await pilot.press("space", "enter")
            assert app.screen is dialog
            assert (
                str(dialog.query_one("#create-playlist-status", Static).render())
                == "Enter a playlist name."
            )
            assert dialog.focused is name
            await pilot.press("escape")
            assert app.screen is browser
            assert browser.focused is browser.query_one("#list-playlist", OptionList)
            assert field.value == "c"


async def test_create_playlist_refreshes_sidebar_and_prevents_duplicate_submit(
    make_client,
):
    started = asyncio.Event()
    finish = asyncio.Event()
    calls = []
    old = entry("old", "Old Playlist")
    created = entry("new", "New Playlist")

    async def handler(request):
        if request.method == "POST":
            assert request.url.path == "/v1/me/playlists"
            calls.append(json.loads(request.content))
            started.set()
            await finish.wait()
            return httpx.Response(201, json=created)
        assert request.method == "GET" and request.url.path == "/v1/me/playlists"
        calls.append("refresh")
        return playlists([created, old] if started.is_set() else [old])

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = make_client(http)
        app = SpotiApp(
            LivePlayback(), saved_items=client.get_saved_items, playlist_client=client
        )
        async with app.run_test(notifications=True) as pilot:
            dialog = await open_create_dialog(app, pilot)
            await app.workers.wait_for_complete()
            dialog.query_one("#playlist-name", Input).value = " New Playlist "
            dialog.query_one(
                "#playlist-description", Input
            ).value = " Test description "
            await pilot.press("tab", "tab", "space", "tab", "enter")
            await asyncio.wait_for(started.wait(), 2)
            await pilot.press("enter", "enter", "escape")
            assert app.screen is dialog
            finish.set()
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert isinstance(app.screen, Browser)
            rows = app.screen.query_one("#list-playlist", OptionList)
            assert app.screen.focused is rows
            assert rows.highlighted == 0
            assert [str(option.prompt).strip("> ") for option in rows.options] == [
                "Old Playlist",
                "New Playlist",
            ]
            assert "Created playlist" in str(app.screen.query_one("Toast").render())
    assert calls == [
        "refresh",
        {"name": "New Playlist", "description": "Test description", "public": True},
        "refresh",
    ]


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        ("permission", "permission"),
        ("scopes", "authorize"),
        ("bad request", "(400)"),
        ("rate limit", "2 seconds"),
        ("timeout", "could not confirm"),
    ],
)
async def test_create_playlist_reports_failures(make_client, failure, message):
    requests = []

    def handler(request):
        assert request.method == "POST"
        requests.append(json.loads(request.content))
        if failure == "timeout":
            raise httpx.ReadTimeout("timed out", request=request)
        status = {"permission": 403, "bad request": 400, "rate limit": 429}[failure]
        return httpx.Response(status, headers={"Retry-After": "2"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        scopes = (
            SCOPE
            if failure != "scopes"
            else " ".join(set(SCOPE.split()) - set(PLAYLIST_EDIT_SCOPES))
        )
        app = browser_app(make_client(http, scopes=scopes))
        async with app.run_test() as pilot:
            dialog = await open_create_dialog(app, pilot)
            dialog.query_one("#playlist-name", Input).value = "Private mix"
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            assert app.screen is dialog
            assert message in str(
                dialog.query_one("#create-playlist-status", Static).render()
            )
            if failure == "timeout":
                await pilot.press("enter")
                await app.workers.wait_for_complete()
            await pilot.press("escape")
            assert isinstance(app.screen, Browser)
    assert requests == (
        []
        if failure == "scopes"
        else [{"name": "Private mix", "description": "", "public": False}]
    )


@pytest.mark.parametrize("public", [False, True])
async def test_create_playlist_requires_only_the_selected_visibility_scope(
    make_client, public
):
    def handler(request):
        assert request.method == "POST"
        assert json.loads(request.content)["public"] is public
        return httpx.Response(201, json=entry("new", "New Playlist"))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        scope = "playlist-modify-public" if public else "playlist-modify-private"
        playlist = await make_client(http, scopes=scope).create_playlist(
            "New Playlist", public=public
        )
        assert playlist.uri == "spotify:playlist:new"


def test_playlist_owner_uses_name_without_exposing_internal_id():
    profile = entry("mix", "Mix", owner="opaque123")
    profile["owner"]["display_name"] = "Readable name"
    owner = parse_result(SearchCategory.PLAYLIST, profile)
    assert owner.byline == "Readable name"
    assert owner.owner_id == "opaque123"
    profile["owner"]["display_name"] = " "
    unknown = parse_result(SearchCategory.PLAYLIST, profile)
    assert unknown.byline == ""
    assert unknown.owner_id == "opaque123"
    assert "Owner" not in dict(unknown.metadata)


@pytest.mark.parametrize("owner_id", ["account123", "another123"])
async def test_playlist_header_only_uses_profile_name_for_the_owner(
    make_client, owner_id
):
    profile_calls = []

    def handler(request):
        if request.url.path == "/v1/me":
            profile_calls.append(request)
            return httpx.Response(
                200, json={"id": "account123", "display_name": "My Spotify Name"}
            )
        assert request.url.path == "/v1/me/playlists"
        return playlists([entry("mix", "A Mix", owner=owner_id)])

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = make_client(http)
        app = SpotiApp(
            LivePlayback(), saved_items=client.get_saved_items, playlist_client=client
        )
        async with app.run_test() as pilot:
            await pilot.press("tab", "tab")
            await app.workers.wait_for_complete()
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            metadata = str(app.screen.query_one("#detail-metadata", Static).render())
            assert "A Mix" in metadata
            assert ("Playlist · My Spotify Name" in metadata) == (
                owner_id == "account123"
            )
            assert owner_id not in metadata
    assert len(profile_calls) == 1


@pytest.mark.parametrize("scenario", ["success", "cancel", "permission", "failure"])
async def test_removal_shortcuts_distinguish_song_and_playlist(make_client, scenario):
    writes = []
    started = asyncio.Event()
    release = asyncio.Event()

    async def handler(request):
        if request.method == "DELETE":
            assert request.url.path == "/v1/me/library"
            writes.append(dict(request.url.params))
            assert not request.content
            started.set()
            await release.wait()
            return httpx.Response(
                {"success": 200, "permission": 403, "failure": 500}[scenario]
            )
        if request.url.path == "/v1/me":
            return httpx.Response(200, json={"id": "me"})
        if request.url.path == "/v1/playlists/owned":
            return httpx.Response(
                200, json={"snapshot_id": "initial", "owner": {"id": "me"}}
            )
        assert request.url.path == "/v1/me/playlists"
        items = [
            {
                "id": "owned",
                "name": "Owned Mix",
                "owner": {"id": "me", "display_name": "Me"},
            },
            {
                "id": "other",
                "name": "Other Mix",
                "owner": {"id": "other", "display_name": "Other"},
            },
        ]
        return playlists(items)

    async def tracks(uri, offset):
        return TrackPage([ContextTrack(0, TRACK, 1000)], None, 1)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = make_client(http)
        app = SpotiApp(
            LivePlayback(),
            context_tracks=tracks,
            saved_items=client.get_saved_items,
            playlist_client=client,
        )
        async with app.run_test(notifications=True) as pilot:
            await pilot.press("tab", "tab")
            await app.workers.wait_for_complete()
            browser = app.screen
            sidebar = browser.query_one("#list-playlist", OptionList)
            await pilot.press("d")
            assert app.screen is browser
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            if scenario in ("success", "failure"):
                browser.query_one("#detail-tracks", TrackList).focus()
                await pilot.press("d")
                await app.workers.wait_for_complete()
                assert isinstance(app.screen, RemoveTrack)
                assert (
                    app.screen.query_one("#remove-dialog").border_title
                    == "Remove Song from Playlist"
                )
                await pilot.press("escape")
            else:
                sidebar.focus()
                await pilot.press("d")
                assert app.screen is browser
            await pilot.press("D")
            assert isinstance(app.screen, RemovePlaylist)
            assert (
                app.screen.query_one("#remove-dialog").border_title
                == "Remove Playlist from Library"
            )
            assert app.screen.query_one("#remove-dialog").styles.border_top == (
                "round",
                Color.parse(GOLD),
            )
            assert not writes
            if scenario == "cancel":
                await pilot.press("escape")
                assert app.screen is browser
                assert browser.focused is sidebar
                assert sidebar.option_count == 2
                assert browser.search.opened_playlist() is not None
            else:
                await pilot.press("enter")
                await asyncio.wait_for(started.wait(), 2)
                await pilot.press("enter", "enter", "escape")
                assert isinstance(app.screen, RemovePlaylist)
                release.set()
                await app.workers.wait_for_complete()
                await pilot.pause()
                assert writes == [{"uris": "spotify:playlist:owned"}]
                if scenario == "success":
                    assert app.screen is browser
                    assert browser.search.opened_playlist() is None
                    assert browser.focused is sidebar
                    assert sidebar.highlighted == 0
                    assert "Other Mix" in str(sidebar.get_option_at_index(0).prompt)
                    assert sidebar.option_count == 1
                    assert "Removed Owned Mix" in str(
                        browser.query_one("Toast").render()
                    )
                else:
                    assert isinstance(app.screen, RemovePlaylist)
                    error = str(app.screen.query_one("#remove-status", Static).render())
                    assert (
                        "denied" if scenario == "permission" else "could not confirm"
                    ) in error
                    await pilot.press("escape")
                    assert sidebar.option_count == 2
                    assert browser.search.opened_playlist() is not None


@pytest.mark.parametrize("key", ["d", "D"])
async def test_removal_shortcuts_are_text_in_search(make_client, key):
    def handler(request):
        pytest.fail(f"Unexpected Spotify request: {request.method} {request.url.path}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        app = browser_app(make_client(http))
        async with app.run_test() as pilot:
            browser = await select_source(app, pilot, "playlist")
            await pilot.press("slash")
            assert browser.search.opened_playlist() is not None
            await pilot.press(key)
            assert app.screen is browser
            field = browser.query_one("#search-query", Input)
            assert browser.focused is field
            assert field.value == key


async def test_shift_d_targets_highlighted_sidebar_playlist_and_preserves_open_one(
    make_client,
):
    writes = []

    def handler(request):
        if request.method == "DELETE":
            assert request.url.path == "/v1/me/library"
            writes.append(request.url.params["uris"])
            return httpx.Response(200)
        assert request.url.path == "/v1/me/playlists"
        return playlists(
            [
                {"id": "first", "name": "Playlist 1", "owner": {"display_name": "Me"}},
                {"id": "second", "name": "Playlist 2", "owner": {"display_name": "Me"}},
            ]
        )

    async def tracks(uri, offset):
        assert uri == "spotify:playlist:first"
        return TrackPage([ContextTrack(0, TRACK, 1000)], None, 1)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = make_client(http)
        app = SpotiApp(
            LivePlayback(),
            context_tracks=tracks,
            saved_items=client.get_saved_items,
            playlist_client=client,
        )
        async with app.run_test() as pilot:
            await pilot.press("tab", "tab")
            await app.workers.wait_for_complete()
            browser = app.screen
            sidebar = browser.query_one("#list-playlist", OptionList)

            await pilot.press("D")
            assert isinstance(app.screen, RemovePlaylist)
            assert app.screen.playlist_uri == "spotify:playlist:first"
            await pilot.press("escape")
            assert browser.focused is sidebar
            assert writes == []

            await pilot.press("enter")
            await app.workers.wait_for_complete()
            detail = browser.search.opened_playlist()
            assert detail is not None
            tracks = browser.query_one("#detail-tracks", TrackList)
            tracks.focus()
            await pilot.press("shift+tab", "down")
            assert browser.focused is sidebar
            assert sidebar.highlighted == 1
            await pilot.press("d")
            assert app.screen is browser
            await pilot.press("D")
            assert isinstance(app.screen, RemovePlaylist)
            assert "Playlist 2" in str(
                app.screen.query_one("#remove-dialog Static").render()
            )
            assert writes == []

            # A sidebar selection change while the modal is open cannot retarget the write.
            sidebar.highlighted = 0
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert writes == ["spotify:playlist:second"]
            assert app.screen is browser and browser.focused is sidebar
            assert sidebar.option_count == 1
            assert sidebar.get_option_at_index(0).id == "spotify:playlist:first"
            assert sidebar.active_index == 0
            assert browser.search.opened_playlist() == detail
            assert tracks.option_count == 1 and tracks.highlighted == 0


@pytest.mark.parametrize("source", ["track", "album", "playlist"])
async def test_context_menu_matches_selection_and_restores_focus(make_client, source):
    writes = []

    async def search(query, category):
        if category is SearchCategory.ALBUM:
            return [SearchResult("The Album", uri="spotify:album:album")]
        return [TRACK, SearchResult("Another Song", uri="spotify:track:another")]

    async def saved(category, offset):
        return LibraryPage(
            [PLAYLIST] if category is SearchCategory.PLAYLIST else [], None
        )

    async def browse(uri, offset):
        return TrackPage([ContextTrack(0, TRACK, 1000)], None, 1)

    async def send(*args):
        pytest.fail("Opening or cancelling a menu must not start playback")

    def handler(request):
        if request.method == "GET":
            assert request.url.path == "/v1/me/library/contains"
            assert request.url.params["uris"] == TRACK.uri
            return httpx.Response(200, json=[False])
        assert (request.method, request.url.path) == ("PUT", "/v1/me/library")
        writes.append(request.url.params["uris"])
        return httpx.Response(400)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = make_client(http)
        app = SpotiApp(
            LivePlayback(send=send),
            search,
            browse,
            saved_items=saved,
            playlist_client=client,
            likes_client=client,
        )
        async with app.run_test(notifications=True) as pilot:
            await pilot.pause()
            await app.workers.wait_for_complete()
            browser = app.screen
            if source == "playlist":
                await pilot.press("tab", "tab")
            else:
                if source == "album":
                    await pilot.press("tab", "3", "slash")
                field = browser.query_one("#search-query", Input)
                await pilot.press("x")
                assert browser.focused is field and field.value == "x"
                field.value = "query"
                await pilot.press("enter")
                await app.workers.wait_for_complete()
            rows = browser.focused
            assert isinstance(rows, OptionList)
            await pilot.press("x")
            await app.workers.wait_for_complete()
            menu = app.screen
            assert isinstance(menu, ContextMenu)
            assert (
                menu.actions
                == {
                    "track": ("Play", "Add to playlist", "Like / Unlike"),
                    "album": ("Open album", "Save / Unsave album"),
                    "playlist": ("Open playlist", "Remove playlist from library"),
                }[source]
            )
            assert menu.query_one("#context-menu-panel").styles.border_top == (
                "round",
                Color.parse(GOLD),
            )
            await pilot.press("down")
            assert menu.query_one(OptionList).highlighted == 1
            await pilot.press("escape")
            assert app.screen is browser and browser.focused is rows
            assert rows.highlighted == 0 and writes == []

            await pilot.press("x")
            await app.workers.wait_for_complete()
            if source == "track":
                rows.highlighted = 1
                await pilot.press("down", "down", "enter")
                await app.workers.wait_for_complete()
                await pilot.pause()
                assert writes == [TRACK.uri]
                assert browser.focused is rows and rows.highlighted == 0
                assert "(400)" in str(browser.query_one("Toast").render())
            else:
                await pilot.press("enter")
                await app.workers.wait_for_complete()
                if source == "album":
                    assert browser.search.opened_album().uri == "spotify:album:album"
                else:
                    assert browser.search.opened_playlist()[1].uri == PLAYLIST.uri
                assert browser.focused is browser.query_one("#detail-tracks")


@pytest.mark.parametrize("editable", [True, False])
async def test_playlist_track_menu_opens_before_checking_access(make_client, editable):
    requests = []
    release = asyncio.Event()

    async def handler(request):
        assert request.method == "GET"
        requests.append(request.url.path)
        await release.wait()
        if request.url.path == "/v1/me":
            return httpx.Response(200, json={"id": "me"})
        assert request.url.path == "/v1/playlists/owned"
        return httpx.Response(
            200,
            json={
                "owner": {"id": "me" if editable else "someone"},
                "snapshot_id": "initial",
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        app = browser_app(make_client(http))
        async with app.run_test(notifications=True) as pilot:
            browser = await select_source(app, pilot, "playlist")
            await pilot.press("x")
            menu = app.screen
            assert isinstance(menu, ContextMenu)
            assert menu.actions == ("Add to playlist", "Remove from playlist")
            assert requests == []

            await pilot.press("down", "enter")
            await pilot.pause()
            status = browser.query_one("#detail-status", Static)
            assert "Checking playlist access" in str(status.render())
            release.set()
            await app.workers.wait_for_complete()
            await pilot.pause()
            if editable:
                assert isinstance(app.screen, RemoveTrack)
                await pilot.press("escape")
            else:
                toast = str(browser.query_one("Toast").render())
                assert "playlists you can edit" in toast
            assert app.screen is browser
            assert browser.focused is browser.query_one("#detail-tracks")
            assert str(status.render()) == ""


async def test_album_context_menu_hides_save_without_library_permissions(make_client):
    async with httpx.AsyncClient() as http:
        client = make_client(http, scopes=" ".join(PLAYLIST_EDIT_SCOPES))

        async def saved(category, offset):
            return LibraryPage(
                [SearchResult("Album", uri="spotify:album:album")]
                if category is SearchCategory.ALBUM
                else [],
                None,
            )

        app = SpotiApp(LivePlayback(), saved_items=saved, likes_client=client)
        async with app.run_test() as pilot:
            await pilot.press("tab", "down", "enter")
            await app.workers.wait_for_complete()
            await pilot.press("x")
            await app.workers.wait_for_complete()
            assert isinstance(app.screen, ContextMenu)
            assert app.screen.actions == ("Open album",)
