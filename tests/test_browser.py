import asyncio

from textual.widgets import Input, OptionList, ProgressBar, Static

from spoti_cli.app import SpotiApp
from spoti_cli.playback import LivePlayback, PlaybackCommand, PlaybackSnapshot, Track
from spoti_cli.screens.browser import Browser
from spoti_cli.screens.library import ACTIVE_STYLE, SidebarRows
from spoti_cli.screens.now_playing import NowPlaying
from spoti_cli.spotify.errors import SpotifyError
from spoti_cli.spotify.search import LibraryPage, SearchCategory, SearchResult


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
        assert isinstance(app.screen, NowPlaying)
        await pilot.press("ctrl+g")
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
        assert boxes[0].region.height < boxes[1].region.height
        assert content.region.width > sidebar.region.width
        assert (
            str(browser.query_one("#mini-player", Static).render())
            == "Ⅱ Paused · Current song — Current artist"
        )
        assert browser.query_one("#browser-progress", ProgressBar).progress == 40

        await pilot.press("down", "enter")
        await app.workers.wait_for_complete()
        rows = browser.query_one("#list-track", OptionList)
        assert browser.focused is rows
        assert rows.render_line(0).text.startswith("> First")
        assert sections.active_index == 0
        sections.focus()
        await pilot.press("down")
        assert sections.highlighted == 1 and sections.active_index == 0
        assert any(
            segment.style and segment.style.color == ACTIVE_STYLE.color
            for segment in sections.render_line(0)
        )
        assert sections.render_line(1).text.startswith("> Saved Albums")
        rows.focus()
        await pilot.press("down", "p")
        await app.workers.wait_for_complete()
        assert commands == [PlaybackCommand.PLAY]
        assert "Playing · Current song" in str(
            browser.query_one("#mini-player", Static).render()
        )
        assert rows.highlighted == 1

        await pilot.press("f6")
        assert browser.focused in sidebar.walk_children()
        await pilot.press("f6")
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
        await pilot.press("ctrl+g")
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

        query.value = "artist"
        await pilot.press("tab", "2")
        await app.workers.wait_for_complete()
        rows = browser.query_one("#search-results", OptionList)
        await pilot.press("enter")
        assert app.screen is browser
        assert "Genres: rock" in str(
            browser.query_one("#detail-metadata", Static).render()
        )
        await pilot.press("escape")
        assert browser.focused is rows
        assert query.value == "artist"
        assert browser.search.category is SearchCategory.ARTIST
        await pilot.press("f6", "tab", "tab")
        assert browser.focused is browser.query_one("#list-playlist")
        await pilot.press("enter")
        assert "Side playlist" in str(
            browser.query_one("#detail-metadata", Static).render()
        )
        await pilot.press("escape")
        assert browser.focused is rows
        assert rows.highlighted == 0
        assert query.value == "artist"
