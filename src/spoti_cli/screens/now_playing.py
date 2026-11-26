import httpx
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.events import Resize
from textual.screen import Screen
from textual.widgets import ProgressBar, Static

from ..playback import FakePlayback, LivePlayback, PlaybackCommand
from ..widgets.artwork import AlbumArtwork
from .mini_player import PROGRESS_INTERVAL, format_time, progress_sample

PLAYBACK_BINDINGS = [
    Binding("p", "toggle_playback", "Play/Pause"),
    Binding("n", "send_playback('next')", "Next"),
    Binding("b", "send_playback('previous')", "Previous"),
    Binding("s", "send_playback('seek')", "Restart"),
    Binding("S", "send_playback('toggle_shuffle')", "Shuffle"),
    Binding("R", "send_playback('cycle_repeat')", "Repeat"),
]


class ShortcutFooter(Static):
    ROWS = (
        ("[p] Play/Pause", "[n] Next", "[b] Previous"),
        ("[Ctrl+G] Browser", "[?] Help", "[q] Quit"),
    )

    def on_resize(self, event: Resize) -> None:
        width = self.content_size.width
        layouts = (
            tuple("    ".join(row) for row in self.ROWS),
            tuple(" ".join(row) for row in self.ROWS),
            ("[p] Play/Pause [n] [b]", "[Ctrl+G] [?] [q]"),
            ("[p] [n] [b]", "^G [?] [q]"),
            ("p n b", "^G ? q"),
            ("pnb", "^G?q"),
            ("pnb", "G?q"),
            ("p", "?"),
        )
        for rows in layouts:
            if all(len(row) <= width for row in rows):
                self.update("\n".join(rows))
                break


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
        self._refreshing = False

    def compose(self) -> ComposeResult:
        track = self.playback.track
        with Vertical(id="player"):
            yield Static("spoti-cli", id="header")
            with Vertical(id="artwork"):
                yield AlbumArtwork(self.artwork_http, id="artwork-pixels")
            with Vertical(id="track-info"):
                yield Static("Now Playing", id="heading")
                yield Static(
                    track.title if track else "—", id="track-title", markup=False
                )
                yield Static(
                    track.artist if track else "—", id="track-artist", markup=False
                )
                yield Static(id="playback-status", markup=False)
                yield ProgressBar(
                    total=track.duration if track else 1,
                    show_percentage=False,
                    show_eta=False,
                    id="progress",
                )
                yield Static(id="playback-time")
                if isinstance(self.playback, LivePlayback):
                    yield Static(id="playback-modes")
            yield ShortcutFooter(id="shortcuts", markup=False)

    def on_resize(self, event: Resize) -> None:
        for artwork in self.query(AlbumArtwork):
            artwork.fit(event.size.height)

    def on_mount(self) -> None:
        self.refresh_playback()
        self._show_playback_modes()
        self.set_interval(PROGRESS_INTERVAL, self.refresh_playback)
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
        shuffle = repeat = "—"
        if snapshot:
            if snapshot.shuffle is not None:
                shuffle = "On" if snapshot.shuffle else "Off"
            if snapshot.repeat is not None:
                repeat = snapshot.repeat.title()
        self.query_one("#playback-modes", Static).update(
            f"Shuffle {shuffle}  Repeat {repeat}"
        )

    def refresh_playback(self) -> None:
        track = self.playback.track
        if (
            isinstance(self.playback, LivePlayback)
            and self.playback.snapshot is not self._shown_snapshot
        ):
            self._shown_snapshot = self.playback.snapshot
            self.query_one(AlbumArtwork).show_url(track.artwork_url if track else None)
            self.query_one("#track-title", Static).update(track.title if track else "—")
            self.query_one("#track-artist", Static).update(
                track.artist if track else "—"
            )
            self.query_one("#progress", ProgressBar).update(
                total=track.duration if track else 1
            )
            self._shown_position = -1.0
            self._shown_seconds = -1
            self._show_playback_modes()
        status = "No active playback"
        if track:
            status = "Ⅱ Playing" if self.playback.is_playing else "▶ Paused"
        if isinstance(self.playback, LivePlayback) and self.playback.message:
            message = self.playback.message
            status = f"{status} (last known) · {message}" if track else message
        if status != self._shown_status:
            self.query_one("#playback-status", Static).update(status)
            self._shown_status = status

        position = progress_sample(
            self.playback.position, track.duration if track else 0
        )
        if position != self._shown_position:
            self.query_one("#progress", ProgressBar).update(progress=position)
            self._shown_position = position
        seconds = int(position)
        if seconds != self._shown_seconds:
            self.query_one("#playback-time", Static).update(
                f"{format_time(seconds)} / {format_time(int(track.duration))}"
                if track
                else "— / —"
            )
            self._shown_seconds = seconds
