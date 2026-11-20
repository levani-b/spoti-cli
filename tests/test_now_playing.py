from textual.widgets import ProgressBar, Static

from spoti_cli.app import SpotiApp
from spoti_cli.playback import FakePlayback


async def test_now_playing_layout_adapts_to_terminal_size() -> None:
    app = SpotiApp()

    async with app.run_test(size=(80, 24)) as pilot:
        screen = app.screen
        player = screen.query_one("#player")
        header = screen.query_one("#header", Static)
        artwork = screen.query_one("#artwork")
        pixels = artwork.query_one("#artwork-pixels", Static)
        label = artwork.query_one("#artwork-label", Static)
        track_info = screen.query_one("#track-info")
        shortcuts = screen.query_one("#shortcuts", Static)

        assert str(header.render()) == "spoti-cli"
        assert str(label.render()) == "Album artwork placeholder"
        assert str(shortcuts.render()) == "[p] Play/Pause   [q] Quit"
        assert player.styles.border_top[0] == "double"
        for section in (header, artwork, track_info):
            assert section.styles.border_bottom[0] == "double"
        assert header.region.bottom <= artwork.region.y
        assert artwork.region.bottom <= track_info.region.y
        assert track_info.region.bottom <= shortcuts.region.y
        assert pixels.display
        assert player.region.width < screen.size.width

        await pilot.resize_terminal(30, 14)
        assert not pixels.display
        assert label.display
        assert player.region.width <= screen.size.width
        assert shortcuts.region.bottom <= screen.size.height

        await pilot.resize_terminal(80, 24)
        assert pixels.display


async def test_now_playing_keyboard_controls() -> None:
    now = 100.0
    playback = FakePlayback(clock=lambda: now)
    app = SpotiApp(playback)

    async with app.run_test(size=(36, 15)) as pilot:
        title = app.screen.query_one("#track-title", Static)
        artist = app.screen.query_one("#track-artist", Static)
        status = app.screen.query_one("#playback-status", Static)
        time_label = app.screen.query_one("#playback-time", Static)
        progress = app.screen.query_one("#progress", ProgressBar)
        assert str(title.render()) == "Midnight Relay"
        assert str(artist.render()) == "Signal Archive"
        assert "Paused" in str(status.render())
        assert str(time_label.render()) == "0:00 / 3:44"

        await pilot.press("p")
        assert "Playing" in str(status.render())
        now += 5
        await pilot.press("p")
        assert "Paused" in str(status.render())
        assert progress.progress == 5
        assert str(time_label.render()) == "0:05 / 3:44"
        now += 10
        assert playback.position == 5

        await pilot.press("q")
        assert app.return_code == 0
