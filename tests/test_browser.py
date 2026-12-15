import asyncio

from rich.color import Color as RichColor
from textual.color import Color
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, ProgressBar, Static

from spoti_cli.app import SpotiApp
from spoti_cli.playback import LivePlayback, PlaybackCommand, PlaybackSnapshot, Track
from spoti_cli.screens.browser import Browser
from spoti_cli.screens.library import ACTIVE_STYLE, SidebarRows
from spoti_cli.screens.now_playing import NowPlaying
from spoti_cli.screens.track_list import PlayingRows
from spoti_cli.spotify.errors import SpotifyError
from spoti_cli.spotify.search import (
    ContextTrack,
    LibraryPage,
    SearchCategory,
    SearchResult,
    TrackPage,
)
from spoti_cli.theme import (
    ACTIVE_GREEN,
    BORDER_MUTED,
    GOLD,
    ROW_HIGHLIGHT,
    TEXT,
    TEXT_MUTED,
)


def assert_active_section(browser, name):
    for section in ("search", "library", "playlists", "content"):
        widget_id = "browser-content" if section == "content" else f"sidebar-{section}"
        box = browser.query_one(f"#{widget_id}")
        assert box.styles.border_top == (
            "double",
            Color.parse(GOLD if section == name else BORDER_MUTED),
        )
        assert box.styles.border_title_color == Color.parse(
            GOLD if section == name else TEXT_MUTED
        )


async def test_browser_sidebar_playback_and_retained_state() -> None:
    saved_calls = []
    commands = []
    playing = False

    async def saved(category, offset):
        saved_calls.append((category, offset))
        return LibraryPage(
            [
                SearchResult(
                    "First saved song", "Artist · Album", "spotify:track:first"
                ),
                SearchResult(
                    "Second saved song", "Artist · Album", "spotify:track:second"
                ),
            ]
            if category is SearchCategory.TRACK
            else [],
            None,
        )

    async def fetch():
        return PlaybackSnapshot(
            Track("Current song", "Current artist", 120), 40, playing
        )

    async def send(command, value):
        nonlocal playing
        commands.append(command)
        playing = command is PlaybackCommand.PLAY

    app = SpotiApp(LivePlayback(fetch, send=send), saved_items=saved)
    async with app.run_test(size=(78, 23)) as pilot:
        await app.workers.wait_for_complete()
        browser = app.screen
        assert isinstance(browser, Browser)
        sidebar = browser.query_one("#browser-sidebar")
        content = browser.query_one("#browser-content")
        sections = browser.query_one("#browser-sections", SidebarRows)
        boxes = [
            browser.query_one(f"#sidebar-{name.lower()}")
            for name in ("Search", "Library", "Playlists")
        ]
        assert [box.border_title for box in boxes] == ["Search", "Library", "Playlists"]
        assert all(box.styles.border_top[0] == "double" for box in boxes)
        assert_active_section(browser, "search")
        assert content.styles.border_top[1] == Color.parse(BORDER_MUTED)
        assert boxes[0].region.height < boxes[1].region.height
        assert content.region.width > sidebar.region.width
        assert (
            str(browser.query_one("#mini-player", Static).render())
            == "▶ Paused · Current song — Current artist"
        )
        assert browser.query_one("#browser-progress", ProgressBar).progress == 40

        await pilot.press("tab", "enter")
        await app.workers.wait_for_complete()
        rows = browser.query_one("#list-track", OptionList)
        assert browser.focused is rows
        assert_active_section(browser, "content")
        assert (
            rows.render_line(0).text.startswith(">")
            and "First" in rows.render_line(0).text
        )
        assert sections.active_index == 0
        sections.focus()
        await pilot.press("down")
        assert sections.highlighted == 1 and sections.active_index == 0
        assert any(
            segment.style and segment.style.color == ACTIVE_STYLE.color
            for segment in sections.render_line(0)
        )
        assert sections.render_line(0).text.startswith("  Liked Songs")
        assert sections.render_line(1).text.startswith("> Saved Albums")
        rows.focus()
        await pilot.press("down", "p")
        await app.workers.wait_for_complete()
        assert commands == [PlaybackCommand.PLAY]
        assert "Playing · Current song" in str(
            browser.query_one("#mini-player", Static).render()
        )
        assert rows.highlighted == 1

        hints = str(browser.query_one("#browser-keys", Static).render())
        assert "[F6]" not in hints and "[m]" not in hints
        await pilot.press("f6", "m")
        assert browser.focused is rows
        await pilot.press("tab")
        assert browser.focused in sidebar.walk_children()
        assert_active_section(browser, "search")
        await pilot.press("shift+tab")
        assert browser.focused is rows
        await pilot.press("ctrl+g")
        assert isinstance(app.screen, NowPlaying)
        await pilot.press("ctrl+g")
        assert app.screen is browser
        assert rows.highlighted == 1
        await pilot.resize_terminal(42, 24)
        assert sidebar.region.bottom <= content.region.y
        assert browser.query_one("#mini-player").region.bottom <= browser.size.height

    assert saved_calls == [(SearchCategory.PLAYLIST, 0), (SearchCategory.TRACK, 0)]


async def test_browser_live_search_loading_empty_error_and_back() -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    async def search(query, category):
        if query == "empty":
            started.set()
            await release.wait()
            return []
        if query == "error":
            raise SpotifyError("Search is currently unavailable.")
        assert category is SearchCategory.ARTIST
        return [SearchResult("Artist result", metadata=(("Genres", "rock"),))]

    async def saved(category, offset):
        assert category is SearchCategory.PLAYLIST
        return LibraryPage(
            [SearchResult("Side playlist", "Owner", "spotify:playlist:side")], None
        )

    app = SpotiApp(LivePlayback(), search, saved_items=saved)
    async with app.run_test() as pilot:
        await pilot.pause()
        browser = app.screen
        query = browser.query_one(Input)
        assert browser.focused is query
        await pilot.press("ctrl+g")
        assert isinstance(app.screen, NowPlaying)
        await pilot.press("ctrl+g")
        assert app.screen is browser and browser.focused is query
        status = browser.query_one("#search-status", Static)
        query.value = "empty"
        await asyncio.wait_for(started.wait(), 2)
        assert "Searching Spotify" in str(status.render())
        release.set()
        await app.workers.wait_for_complete()
        assert "No tracks found" in str(status.render())
        query.value = "error"
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        assert "Search is currently unavailable" in str(status.render())

        await pilot.press("slash")
        query.value = "artist"
        await pilot.press("tab", "2")
        await app.workers.wait_for_complete()
        rows = browser.query_one("#search-results", OptionList)
        await pilot.press("tab", "tab", "enter")
        assert app.screen is browser
        assert "Genres: rock" in str(
            browser.query_one("#detail-metadata", Static).render()
        )
        await pilot.press("escape")
        assert browser.focused is rows
        assert query.value == "artist"
        assert browser.search.category is SearchCategory.ARTIST
        await pilot.press("shift+tab")
        assert browser.focused is browser.query_one("#list-playlist")
        await pilot.press("enter")
        assert_active_section(browser, "playlists")
        assert "Side playlist" in str(
            browser.query_one("#detail-metadata", Static).render()
        )
        await pilot.press("escape")
        assert browser.focused is rows
        assert rows.highlighted == 0
        assert_active_section(browser, "content")
        assert query.value == "artist"


async def test_browser_cycles_sections_and_preserves_focus_during_search() -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    commands = []

    async def search(query, category):
        started.set()
        await release.wait()
        return [
            SearchResult("First", uri="spotify:track:first"),
            SearchResult("Second", uri="spotify:track:second"),
        ]

    async def saved(category, offset):
        return LibraryPage(
            [
                SearchResult("First playlist", uri="spotify:playlist:first"),
                SearchResult("Second playlist", uri="spotify:playlist:second"),
            ],
            None,
        )

    async def send(command, value):
        commands.append(command)

    app = SpotiApp(LivePlayback(send=send), search, saved_items=saved)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        await app.workers.wait_for_complete()
        browser = app.screen
        query = browser.query_one("#search-query", Input)
        library = browser.query_one("#browser-sections", OptionList)
        playlists = browser.query_one("#list-playlist", OptionList)
        results = browser.query_one("#search-results", OptionList)
        sections = [
            ("search", query),
            ("library", library),
            ("playlists", playlists),
            ("content", results),
        ]
        for key, order in (("tab", [1, 2, 0]), ("shift+tab", [2, 1, 0])):
            for index in order:
                await pilot.press(key)
                name, widget = sections[index]
                assert browser.focused is widget
                assert_active_section(browser, name)

        await pilot.click("#sidebar-library", offset=(0, 0))
        assert browser.focused is library
        assert_active_section(browser, "library")
        await pilot.press("down")
        assert library.highlighted == 1

        await pilot.press("tab", "down")
        assert playlists.highlighted == 1
        await pilot.press("slash")
        assert browser.focused is query
        await pilot.press("slash", "p", "n", "q", "2")
        assert query.value == "/pnq2"
        assert commands == []
        await pilot.press("enter")
        await asyncio.wait_for(started.wait(), 2)
        assert browser.focused is results
        await pilot.press("shift+tab")
        assert browser.focused is playlists
        assert_active_section(browser, "playlists")

        release.set()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert browser.focused is playlists
        assert playlists.highlighted == 1
        assert_active_section(browser, "playlists")
        await pilot.press("tab", "down")
        assert results.highlighted == 1
        assert_active_section(browser, "content")
        await pilot.click("#search-query")
        assert browser.focused is query
        assert_active_section(browser, "search")


async def test_empty_search_notifies_and_leaves_open_content_alone() -> None:
    requests = []

    async def search(query, category):
        requests.append(query)
        return [SearchResult("Kept result", uri="spotify:track:kept")]

    app = SpotiApp(LivePlayback(), search)
    async with app.run_test(notifications=True) as pilot:
        await pilot.press("enter")
        browser = app.screen
        field = browser.query_one(Input)
        assert browser.focused is field
        assert_active_section(browser, "search")
        await pilot.pause()
        assert len(browser.query("Toast")) == 1
        assert "Enter a search term" in str(browser.query_one("Toast").render())
        await pilot.pause(2.1)
        assert not browser.query("Toast")
        assert requests == []

        field.value = "kept"
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        rows = browser.query_one("#search-results", OptionList)
        assert rows.option_count == 1
        assert browser.focused is rows
        await pilot.press("slash")
        field.value = "   "
        await pilot.press("enter")
        await pilot.pause(0.4)
        assert browser.focused is field
        assert_active_section(browser, "search")
        assert rows.option_count == 1
        assert "Enter a search term" in str(browser.query_one("Toast").render())
        assert requests == ["kept"]


async def test_category_reload_holds_focus_until_user_moves() -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    async def search(query, category):
        if category is SearchCategory.ARTIST:
            started.set()
            await release.wait()
            return []
        return [SearchResult("Initial track", uri="spotify:track:initial")]

    app = SpotiApp(LivePlayback(), search)
    async with app.run_test() as pilot:
        await pilot.pause()
        browser = app.screen
        field = browser.query_one(Input)
        field.value = "term"
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        assert_active_section(browser, "content")
        await pilot.press("2")
        await asyncio.wait_for(started.wait(), 2)
        await pilot.pause()
        assert browser.focused is browser.query_one("#search-results")
        assert_active_section(browser, "content")
        await pilot.press("shift+tab")
        assert_active_section(browser, "playlists")
        release.set()
        await app.workers.wait_for_complete()
        assert_active_section(browser, "playlists")
        await pilot.press("tab")
        assert browser.focused is field
        assert_active_section(browser, "search")


def visible_selection_markers(browser):
    markers = []
    yellow = RichColor.parse(TEXT)
    gray = RichColor.parse(ROW_HIGHLIGHT)
    green = RichColor.parse(ACTIVE_GREEN)
    for rows in browser.query(PlayingRows):
        if not rows.region.height:
            continue
        for y in range(rows.size.height):
            line = rows.render_line(y)
            selected = line.text.startswith(">")
            styles = [segment.style for segment in line if segment.style]
            if selected:
                assert any(
                    style.bgcolor == gray and style.color in (yellow, green)
                    for style in styles
                )
                markers.append((rows.id, line.text.strip()))
            else:
                assert all(style.bgcolor != gray for style in styles)
    return markers


async def test_browser_selection_follows_focus_while_opened_items_stay_marked() -> None:
    album = SearchResult("Saved record", uri="spotify:album:record")
    tracks = [
        ContextTrack(0, SearchResult("First song", uri="spotify:track:first"), 1000),
        ContextTrack(1, SearchResult("Second song", uri="spotify:track:second"), 1000),
    ]

    async def saved(category, offset):
        return LibraryPage(
            {
                SearchCategory.PLAYLIST: [
                    SearchResult("Playlist 1", uri="spotify:playlist:first"),
                    SearchResult("Playlist 2", uri="spotify:playlist:second"),
                ],
                SearchCategory.ALBUM: [album],
            }.get(category, []),
            None,
        )

    async def search(query, category):
        return [track.result for track in tracks]

    async def context(uri, offset):
        return TrackPage(tracks, None)

    async def fetch():
        return PlaybackSnapshot(
            Track("First song", "Artist", 1, uri=tracks[0].result.uri), 0, True
        )

    app = SpotiApp(LivePlayback(fetch), search, context, saved_items=saved)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        await app.workers.wait_for_complete()
        browser = app.screen
        sidebar = browser.query_one("#list-playlist", SidebarRows)
        library = browser.query_one("#browser-sections", SidebarRows)
        assert visible_selection_markers(browser) == []
        assert_active_section(browser, "search")

        await pilot.press("tab")
        assert visible_selection_markers(browser) == [
            ("browser-sections", "> Liked Songs")
        ]
        await pilot.press("tab")
        assert visible_selection_markers(browser) == [("list-playlist", "> Playlist 1")]
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        await pilot.pause()
        markers = visible_selection_markers(browser)
        assert [marker[0] for marker in markers] == ["list-playlist", "detail-tracks"]
        assert markers[0][1] == "> Playlist 1"
        assert markers[1][1].startswith(">") and "First song" in markers[1][1]
        assert any(
            segment.style
            and segment.style.color == RichColor.parse(ACTIVE_GREEN)
            and segment.style.bgcolor == RichColor.parse(ROW_HIGHLIGHT)
            for segment in browser.query_one("#detail-tracks", PlayingRows).render_line(
                0
            )
        )
        assert_active_section(browser, "content")
        assert sidebar.active_index == 0
        await pilot.press("down")
        assert (
            visible_selection_markers(browser)[1][1].startswith(">")
            and "Second song" in visible_selection_markers(browser)[1][1]
        )
        await pilot.press("tab")
        assert visible_selection_markers(browser) == []
        assert_active_section(browser, "search")
        await pilot.press("tab")
        assert visible_selection_markers(browser) == [
            ("browser-sections", "> Liked Songs")
        ]
        assert_active_section(browser, "library")
        await pilot.press("tab")
        assert visible_selection_markers(browser) == [("list-playlist", "> Playlist 1")]
        await pilot.press("down")
        assert visible_selection_markers(browser) == [("list-playlist", "> Playlist 2")]
        assert_active_section(browser, "playlists")
        assert any(
            seg.style and seg.style.color == ACTIVE_STYLE.color
            for seg in sidebar.render_line(0)
        )
        await pilot.press("slash")
        assert visible_selection_markers(browser) == []
        assert_active_section(browser, "search")
        await pilot.press("tab", "tab")
        assert visible_selection_markers(browser) == [("list-playlist", "> Playlist 2")]
        assert sidebar.highlighted == 1
        assert sidebar.active_index == 0
        assert browser.search.opened_playlist()[1].name == "Playlist 1"
        await pilot.press("tab")
        markers = visible_selection_markers(browser)
        assert [marker[0] for marker in markers] == ["list-playlist", "detail-tracks"]
        assert markers[0][1] == "> Playlist 2"
        assert markers[1][1].startswith(">") and "Second song" in markers[1][1]
        assert_active_section(browser, "content")
        assert browser.search.opened_playlist()[1].name == "Playlist 1"
        await pilot.press("shift+tab", "enter")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert sidebar.active_index == 1
        assert browser.search.opened_playlist()[1].name == "Playlist 2"

        await app.push_screen(ModalScreen())
        await pilot.pause()
        assert visible_selection_markers(browser) == []
        assert_active_section(browser, None)
        await app.pop_screen()
        await pilot.pause()
        assert [marker[0] for marker in visible_selection_markers(browser)] == [
            "list-playlist",
            "detail-tracks",
        ]
        assert_active_section(browser, "content")

        await pilot.press("slash")
        assert visible_selection_markers(browser) == []
        browser.query_one("#search-query", Input).value = "First song"
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        assert library.active_index is None and sidebar.active_index is None
        [(list_id, selection)] = visible_selection_markers(browser)
        assert list_id == "search-results" and selection[6:].startswith("First song")

        await pilot.press("down")
        [(list_id, selection)] = visible_selection_markers(browser)
        assert list_id == "search-results" and selection[6:].startswith("Second song")

        await pilot.press("tab", "tab")
        assert visible_selection_markers(browser) == [
            ("browser-sections", "> Liked Songs")
        ]
        await pilot.press("down")
        assert visible_selection_markers(browser) == [
            ("browser-sections", "> Saved Albums")
        ]
        assert library.active_index is None
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert library.active_index == 1
        assert visible_selection_markers(browser) == [
            ("browser-sections", "> Saved Albums"),
            ("list-album", "> Saved record"),
        ]
        assert_active_section(browser, "content")
        await pilot.press("tab", "tab")
        assert visible_selection_markers(browser) == [
            ("browser-sections", "> Saved Albums"),
        ]
        await pilot.press("up")
        assert visible_selection_markers(browser) == [
            ("browser-sections", "> Liked Songs"),
        ]
        assert library.active_index == 1
        await pilot.press("tab", "tab")
        assert visible_selection_markers(browser) == [
            ("browser-sections", "> Liked Songs"),
            ("list-album", "> Saved record"),
        ]
        await pilot.press("up")
        assert browser.focused is browser.query_one("#list-album")
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert library.active_index == 1
        assert [marker[0] for marker in visible_selection_markers(browser)] == [
            "browser-sections",
            "detail-tracks",
        ]
        assert visible_selection_markers(browser)[0][1] == "> Liked Songs"
        await pilot.press("slash")
        assert visible_selection_markers(browser) == []
        browser.query_one("#search-query", Input).value = "Second query"
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        assert library.active_index is None and sidebar.active_index is None
        [(list_id, selection)] = visible_selection_markers(browser)
        assert list_id == "search-results" and selection[6:].startswith("First song")
