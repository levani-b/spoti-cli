import asyncio
from io import BytesIO

import httpx
from PIL import Image
from textual.widgets import Input, OptionList, ProgressBar, Static

from spoti_cli.app import SpotiApp
from spoti_cli.playback import LivePlayback, PlaybackCommand, PlaybackSnapshot, Track
from spoti_cli.screens.browser import Browser
from spoti_cli.screens.now_playing import NowPlaying
from spoti_cli.spotify.search import SearchCategory, SearchResult
from spoti_cli.widgets.artwork import AlbumArtwork


async def test_browser_first_keeps_browsing_and_player_in_sync() -> None:
    snapshot = None
    playback_reads = []
    artwork_requests = []
    cover = BytesIO()
    Image.new("RGB", (8, 8), "blue").save(cover, format="PNG")

    async def fetch():
        playback_reads.append(snapshot)
        return snapshot

    async def send(command, uri):
        nonlocal snapshot
        assert command is PlaybackCommand.PLAY
        snapshot = PlaybackSnapshot(
            Track("Playing track", "Artist", 100, uri, "https://i.scdn.co/cover"),
            4,
            True,
        )

    async def search(query, category):
        assert (query, category) == ("track", SearchCategory.TRACK)
        return [SearchResult(f"Track {i}", uri=f"spotify:track:{i}") for i in range(20)]

    def respond(request):
        artwork_requests.append(request.url.path)
        return httpx.Response(200, content=cover.getvalue())

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        app = SpotiApp(LivePlayback(fetch, send=send), search, artwork_http=http)
        async with app.run_test(size=(80, 24)) as pilot:
            await app.workers.wait_for_complete()
            browser = app.screen
            assert isinstance(browser, Browser)
            assert playback_reads == [None]
            query = browser.query_one(Input)
            assert query.has_focus
            player = app.screen_stack[-2]
            assert isinstance(player, NowPlaying)
            title = player.query_one("#track-title", Static)
            status = player.query_one("#playback-status", Static)
            progress = player.query_one("#progress", ProgressBar)
            assert str(status.render()) == "No active playback"

            await pilot.press(*"track", "enter")
            await app.workers.wait_for_complete()
            await pilot.press("end")
            rows = browser.query_one("#search-results", OptionList)
            await pilot.pause()
            selection = rows.highlighted
            scroll = rows.scroll_offset
            assert selection == 19 and scroll.y > 0
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            async with asyncio.timeout(3):
                while progress.progress < 4.5:
                    await pilot.pause(0.1)
            assert app.screen is browser and rows.has_focus
            assert (rows.highlighted, rows.scroll_offset) == (selection, scroll)
            assert str(title.render()) == "Playing track"
            assert progress.progress >= 4.5
            assert artwork_requests == ["/cover"]

            await pilot.press("ctrl+g")
            assert app.screen is player
            assert str(player.query_one(AlbumArtwork).render()).startswith("▀")
            await pilot.press("ctrl+g")
            assert app.screen is browser and rows.has_focus
            assert (rows.highlighted, rows.scroll_offset) == (selection, scroll)
            assert query.value == "track"

            snapshot = None
            await pilot.press("r")
            await app.workers.wait_for_complete()
            async with asyncio.timeout(3):
                while progress.progress != 0:
                    await pilot.pause(0.1)
            assert str(title.render()) == ""
            assert str(status.render()) == "No active playback"
            assert progress.progress == 0


async def test_live_play_pause_and_idle_indicators_match_across_screens() -> None:
    track = Track("Song", "Artist", 120, "spotify:track:song")
    snapshot = PlaybackSnapshot(track, 15, False)
    commands = []

    async def fetch():
        return snapshot

    async def send(command, value):
        nonlocal snapshot
        commands.append(command)
        snapshot = PlaybackSnapshot(track, 15, command is PlaybackCommand.PLAY)

    app = SpotiApp(LivePlayback(fetch, send=send))
    async with app.run_test() as pilot:
        await app.workers.wait_for_complete()
        browser = app.screen
        mini_player = browser.query_one("#mini-player", Static)
        assert str(mini_player.render()) == "‖ Song · Artist"
        await pilot.press("tab", "p")
        await app.workers.wait_for_complete()
        assert commands == [PlaybackCommand.PLAY]
        assert app.screen is browser
        assert str(mini_player.render()) == "▶ Song · Artist"

        await pilot.press("ctrl+g")
        status = app.screen.query_one("#playback-status", Static)
        assert str(status.render()) == "▶ Playing"
        await pilot.press("p")
        await app.workers.wait_for_complete()
        assert commands == [PlaybackCommand.PLAY, PlaybackCommand.PAUSE]
        assert str(status.render()) == "‖ Paused"
        await pilot.press("ctrl+g")
        assert str(mini_player.render()) == "‖ Song · Artist"

        snapshot = None
        await pilot.press("r")
        await app.workers.wait_for_complete()
        assert str(mini_player.render()) == "Nothing playing"
        await pilot.press("ctrl+g")
        assert str(status.render()) == "No active playback"
        player = app.screen
        assert player.has_class("idle")
        assert not player.query_one("#track-info").display
        assert not player.query_one("#artwork-pixels").display
        assert player.query_one("#idle-art").display
        assert str(player.query_one("#idle-title").render()) == "Nothing playing"
        assert str(player.query_one("#idle-hint").render()) == (
            "Start playback in Spotify, or press ctrl+g to browse"
        )
