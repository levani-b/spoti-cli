from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import Screen
from textual.widgets import Footer, ProgressBar, Static

from ..playback import FakePlayback


def format_time(seconds: int) -> str:
    minutes, seconds = divmod(seconds, 60)
    return f"{minutes}:{seconds:02}"


class NowPlaying(Screen[None]):
    BINDINGS = [Binding("p", "toggle_playback", "Play/Pause")]

    def __init__(self, playback: FakePlayback) -> None:
        super().__init__()
        self.playback = playback
        self._shown_position = -1
        self._shown_status = ""

    def compose(self) -> ComposeResult:
        track = self.playback.track
        with Vertical(id="player"):
            yield Static("NOW PLAYING", id="heading")
            yield Static(track.title, id="track-title", markup=False)
            yield Static(track.artist, id="track-artist", markup=False)
            yield Static(id="playback-status")
            yield ProgressBar(
                total=track.duration,
                show_percentage=False,
                show_eta=False,
                id="progress",
            )
            yield Static(id="playback-time")
        yield Footer()

    def on_mount(self) -> None:
        self.refresh_playback()
        self.set_interval(0.25, self.refresh_playback)

    def action_toggle_playback(self) -> None:
        self.playback.toggle()
        self.refresh_playback()

    def refresh_playback(self) -> None:
        status = "▶ Playing" if self.playback.is_playing else "Ⅱ Paused"
        if status != self._shown_status:
            self.query_one("#playback-status", Static).update(status)
            self._shown_status = status

        position = int(self.playback.position)
        if position != self._shown_position:
            duration = self.playback.track.duration
            self.query_one("#progress", ProgressBar).update(progress=position)
            self.query_one("#playback-time", Static).update(
                f"{format_time(position)} / {format_time(duration)}"
            )
            self._shown_position = position
