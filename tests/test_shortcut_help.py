import asyncio

from textual.widgets import Input, OptionList

from spoti_cli.app import SpotiApp
from spoti_cli.playback import FakePlayback, LivePlayback
from spoti_cli.screens.shortcut_help import ShortcutHelp
from spoti_cli.spotify.search import LibraryPage, SearchResult
from spoti_cli.theme import ACTIVE_GREEN


async def test_player_help_and_playback() -> None:
    now = 100.0
    playback = FakePlayback(clock=lambda: now)
    app = SpotiApp(playback)
    async with app.run_test() as pilot:
        player = app.screen
        await pilot.press("p", "question_mark")
        help_screen = app.screen
        assert isinstance(help_screen, ShortcutHelp)
        text = help_screen.contents.plain
        assert "Navigation" in text and "q  Quit" in text
        assert "Playback" in text and "p  Play/Pause" in text
        assert "Next" not in text and "Actions" not in text and "Search" not in text
        panel = help_screen.query_one("#shortcut-help-panel")
        assert panel.styles.border_top[0] == "double"
        assert panel.styles.border_top[1].hex.lower() == ACTIVE_GREEN.lower()

        now += 2
        await pilot.press("p")
        assert playback.is_playing and playback.position == 2
        await pilot.press("question_mark")
        assert app.screen is player
        await pilot.press("question_mark", "escape")
        assert app.screen is player


async def test_browser_help_preserves_focus_scroll_and_search_work() -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    async def search(query, category):
        started.set()
        await release.wait()
        return [SearchResult(f"Track {i}", uri=f"spotify:track:{i}") for i in range(30)]

    async def saved(category, offset):
        return LibraryPage([], None)

    async def send(command, value):
        raise AssertionError("Help must not pass playback keys through")

    app = SpotiApp(LivePlayback(send=send), search, saved_items=saved)
    async with app.run_test(size=(75, 22)) as pilot:
        await pilot.press("ctrl+g", "question_mark")
        browser = app.screen
        query = browser.query_one(Input)
        assert query.has_focus and query.value == "?"
        await pilot.press("backspace", "r", "o", "c", "k", "enter")
        await asyncio.wait_for(started.wait(), timeout=2)
        await pilot.press("question_mark")
        assert isinstance(app.screen, ShortcutHelp)
        release.set()
        await app.workers.wait_for_complete()
        await pilot.press("escape")

        results = browser.query_one("#search-results", OptionList)
        assert app.screen is browser and results.has_focus
        assert results.option_count == 30
        await pilot.press("end")
        await pilot.pause()
        selected, scroll = results.highlighted, results.scroll_y
        assert scroll > 0

        await pilot.press("question_mark")
        help_screen = app.screen
        assert isinstance(help_screen, ShortcutHelp)
        text = help_screen.contents.plain
        for snippet in (
            "Navigation",
            "Playback",
            "Search",
            "Actions",
            "Shift+Tab",
            "s  Restart",
            "2  Artists",
            "4  Playlists",
            "x  Item actions",
        ):
            assert snippet in text
        for outdated in (
            "F6",
            "Volume",
            "Load more",
            "Create playlist",
            "Add to playlist",
        ):
            assert outdated not in text

        panel = help_screen.query_one("#shortcut-help-panel")
        await pilot.press("end", "p")
        await pilot.pause(0.3)
        assert panel.scroll_y > 0
        await pilot.press("escape")
        assert app.screen is browser and results.has_focus
        assert (results.highlighted, results.scroll_y) == (selected, scroll)
