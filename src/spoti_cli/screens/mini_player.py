from textual.content import Content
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


# LivePlayback reports this when nothing plays; the views say it their own way.
NO_PLAYBACK_MESSAGE = "No active playback"
IDLE_LABEL = "Nothing playing"
PLAYING_ICON = "▶"
PAUSED_ICON = "‖"


def state_icon(is_playing: bool) -> str:
    """The icon shows the playback state, not the action a key would take."""
    return PLAYING_ICON if is_playing else PAUSED_ICON


class MiniPlayer(Static):
    def __init__(self, playback: LivePlayback) -> None:
        super().__init__(id="mini-player", markup=False)
        self.playback = playback
        self._label: tuple[object, ...] = ()

    def sync(self) -> None:
        track = self.playback.track
        if track:
            label = (state_icon(self.playback.is_playing), track.title, track.artist)
        else:
            message = self.playback.message
            label = (IDLE_LABEL if message in ("", NO_PLAYBACK_MESSAGE) else message,)
        if label == self._label:
            return
        self._label = label
        if track:
            icon, title, artist = label
            parts = [(f"{icon} ", "$playing"), title]
            if artist:
                parts.append((f" · {artist}", "$text-muted"))
            self.update(Content.assemble(*parts))
        else:
            self.update(Content.styled(label[0], "$text-muted"))
