from textual.widgets import Static

from ..playback import LivePlayback

PROGRESS_INTERVAL = 0.5


def format_time(seconds: int) -> str:
    minutes, seconds = divmod(seconds, 60)
    return f"{minutes}:{seconds:02}"


def progress_sample(position: float, duration: float) -> float:
    """Show half-second steps, including the exact end of the track."""
    if position >= duration:
        return duration
    return int(position / PROGRESS_INTERVAL) * PROGRESS_INTERVAL


class MiniPlayer(Static):
    def __init__(self, playback: LivePlayback) -> None:
        super().__init__(id="mini-player", markup=False)
        self.playback = playback
        self._label = ""

    def sync(self) -> None:
        track = self.playback.track
        if track:
            status = "▶ Playing" if self.playback.is_playing else "Ⅱ Paused"
            label = f"{status} · {track.title} — {track.artist}"
        else:
            label = self.playback.message or "No active playback"
        if label != self._label:
            self.update(label)
            self._label = label
