from textual.widgets import ProgressBar, Static

from spoti_cli.app import SpotiApp
from spoti_cli.playback import FakePlayback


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
