import httpx
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.content import Content
from textual.events import Resize
from textual.screen import Screen
from textual.widgets import ProgressBar, Static

from ..playback import FakePlayback, LivePlayback, PlaybackCommand
from ..widgets.artwork import AlbumArtwork
from ..widgets.hints import Hint, HintBar
from ..widgets.progress import TrackProgress
from .mini_player import (
    IDLE_LABEL,
    NO_PLAYBACK_MESSAGE,
    PROGRESS_INTERVAL,
    format_time,
    progress_sample,
    state_icon,
)

PLAYBACK_BINDINGS = [
    Binding("p", "toggle_playback", "Play/Pause"),
    Binding("n", "send_playback('next')", "Next"),
    Binding("b", "send_playback('previous')", "Previous"),
    Binding("s", "send_playback('seek')", "Restart"),
    Binding("S", "send_playback('toggle_shuffle')", "Shuffle"),
    Binding("R", "send_playback('cycle_repeat')", "Repeat"),
]


PLAYER_HINTS = (
    Hint("p", "play/pause", ("toggle_playback",)),
    Hint("n", "next", ("send_playback('next')",)),
    Hint("b", "prev", ("send_playback('previous')",)),
    Hint("^g", "browse", ("open_browser",)),
    Hint("?", "help", ("shortcut_help",)),
    Hint("q", "quit", ("quit",)),
)
IDLE_ART = "\n".join(
    (
        "   █▀▄  ",
        "   █  ▀▄",
        "   █    ",
        "▄▄▄█    ",
        "▀▀▀▀    ",
    )
)
IDLE_HINT = "Start playback in Spotify, or press ctrl+g to browse"
SHUFFLE_ICON = "⇄"
REPEAT_ICONS = {"track": "↻¹"}
REPEAT_ICON = "↻"
# Spotify can take a moment to report the next track.
MAX_END_CHECKS = 3


class NowPlaying(Screen[None]):
    BINDINGS = [
        *PLAYBACK_BINDINGS,
        Binding("r", "refresh_spotify", "Connect/Retry"),
        Binding("ctrl+g", "open_browser", "Browser"),
    ]

    def __init__(
        self,
        playback: FakePlayback | LivePlayback,
        artwork_http: httpx.AsyncClient | None = None,
    ) -> None:
        super().__init__()
        self.playback = playback
        self.artwork_http = artwork_http
        self._shown_snapshot = None
        self._shown_position = -1.0
        self._shown_seconds = -1
        self._shown_status = ""
        self._end_checks = 0
        self._refreshing = False

    def compose(self) -> ComposeResult:
        track = self.playback.track
        with Vertical(id="player") as player:
            player.border_title = "spoti-cli"
            with Vertical(id="artwork"):
                yield AlbumArtwork(self.artwork_http, id="artwork-pixels")
                yield Static(IDLE_ART, id="idle-art", markup=False)
            with Vertical(id="idle-info"):
                yield Static(IDLE_LABEL, id="idle-title", markup=False)
                yield Static(IDLE_HINT, id="idle-hint", markup=False)
            with Vertical(id="track-info"):
                yield Static(
                    track.title if track else "", id="track-title", markup=False
                )
                yield Static(
                    track.artist if track else "", id="track-artist", markup=False
                )
                with Horizontal(id="progress-row"):
                    yield Static(id="playback-elapsed")
                    yield TrackProgress(track.duration if track else 1, id="progress")
                    yield Static(id="playback-duration")
                with Horizontal(id="playback-state"):
                    yield Static(id="playback-status", markup=False)
                    if isinstance(self.playback, LivePlayback):
                        yield Static(id="playback-modes")
        yield HintBar(PLAYER_HINTS, id="shortcuts")

    def on_resize(self, event: Resize) -> None:
        for artwork in self.query(AlbumArtwork):
            artwork.fit(event.size.height)

    def on_mount(self) -> None:
        self.refresh_playback()
        self._show_playback_modes()
        self.set_interval(PROGRESS_INTERVAL, self._tick)
        if isinstance(self.playback, LivePlayback):
            self._request_refresh()
            self.set_interval(5, self._request_refresh)

    def on_screen_resume(self) -> None:
        if self.is_mounted:
            self.refresh_playback()

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool:
        if action in ("toggle_playback", "send_playback"):
            if isinstance(self.playback, FakePlayback):
                return action == "toggle_playback"
            return self.playback.send is not None
        if action == "refresh_spotify":
            return isinstance(self.playback, LivePlayback)
        if action == "open_browser":
            return isinstance(self.playback, LivePlayback)
        return True

    def action_toggle_playback(self) -> None:
        if isinstance(self.playback, FakePlayback):
            self.playback.toggle()
            self.refresh_playback()
        else:
            self.action_send_playback(PlaybackCommand.TOGGLE)

    def action_send_playback(self, command: str) -> None:
        if isinstance(self.playback, LivePlayback):
            self._fetch_playback(self.playback, command=PlaybackCommand(command))

    def action_refresh_spotify(self) -> None:
        self._request_refresh(interactive=True)

    def action_open_browser(self) -> None:
        self.app.open_browser()

    def _request_refresh(self, interactive: bool = False) -> None:
        if isinstance(self.playback, LivePlayback) and not self._refreshing:
            self._refreshing = True
            self._fetch_playback(self.playback, interactive)

    @work
    async def _fetch_playback(
        self,
        playback: LivePlayback,
        interactive: bool = False,
        command: PlaybackCommand | None = None,
    ) -> None:
        try:
            if command is None:
                if interactive and playback.needs_sign_in:
                    playback.message = "Complete Spotify sign-in in your browser…"
                    self.refresh_playback()
                await playback.refresh(interactive)
            else:
                await playback.command(command)
            self.refresh_playback()
            self.app.sync_browser_playback()
        finally:
            if command is None:
                self._refreshing = False

    def _show_playback_modes(self) -> None:
        if not isinstance(self.playback, LivePlayback):
            return
        snapshot = self.playback.snapshot
        shuffle = bool(snapshot and snapshot.shuffle)
        repeat = snapshot.repeat if snapshot else None
        repeating = repeat not in (None, "off")
        # Gold when a mode is on, muted when it is off or unknown.
        self.query_one("#playback-modes", Static).update(
            Content.assemble(
                (SHUFFLE_ICON, "$primary" if shuffle else "$text-muted"),
                "  ",
                (
                    REPEAT_ICONS.get(repeat or "", REPEAT_ICON),
                    "$primary" if repeating else "$text-muted",
                ),
            )
        )

    def _check_track_end(self) -> None:
        """Look for the next track as soon as the current one should have ended."""
        track = self.playback.track
        if track is None or not self.playback.is_playing:
            return
        remaining = track.duration - self.playback.position
        if remaining > 5:
            self._end_checks = 0
        elif remaining <= 0 and self._end_checks < MAX_END_CHECKS:
            self._end_checks += 1
            self._request_refresh()

    def _tick(self) -> None:
        self.refresh_playback()
        self._check_track_end()

    def refresh_playback(self) -> None:
        track = self.playback.track
        self.set_class(track is None, "idle")
        if (
            isinstance(self.playback, LivePlayback)
            and self.playback.snapshot is not self._shown_snapshot
        ):
            self._shown_snapshot = self.playback.snapshot
            self.query_one(AlbumArtwork).show_url(track.artwork_url if track else None)
            self.query_one("#track-title", Static).update(track.title if track else "")
            self.query_one("#track-artist", Static).update(
                track.artist if track else ""
            )
            self.query_one("#progress", ProgressBar).update(
                total=track.duration if track else 1
            )
            self._shown_position = -1.0
            self._shown_seconds = -1
            self._show_playback_modes()
        status = NO_PLAYBACK_MESSAGE
        if track:
            playing = self.playback.is_playing
            status = f"{state_icon(playing)} {'Playing' if playing else 'Paused'}"
        if isinstance(self.playback, LivePlayback) and self.playback.message:
            message = self.playback.message
            status = f"{status} (last known) · {message}" if track else message
        if status != self._shown_status:
            content = Content.styled(status, "$text-muted")
            if track:
                content = content.stylize("$playing", 0, 1)
            self.query_one("#playback-status", Static).update(content)
            self._shown_status = status
            if not track:
                message = getattr(self.playback, "message", "")
                if message == NO_PLAYBACK_MESSAGE:
                    message = ""
                self.query_one("#idle-hint", Static).update(message or IDLE_HINT)

        position = progress_sample(
            self.playback.position, track.duration if track else 0
        )
        if position != self._shown_position:
            self.query_one("#progress", ProgressBar).update(progress=position)
            self._shown_position = position
        seconds = int(position)
        if seconds != self._shown_seconds:
            self.query_one("#playback-elapsed", Static).update(
                format_time(seconds) if track else ""
            )
            self.query_one("#playback-duration", Static).update(
                format_time(int(track.duration)) if track else ""
            )
            self._shown_seconds = seconds
