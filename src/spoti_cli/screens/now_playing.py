from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.events import Resize
from textual.screen import Screen
from textual.widgets import ProgressBar, Static

from ..playback import FakePlayback, LivePlayback, PlaybackCommand
from .library import Library, SavedItems
from .search import ArtistReleases, CatalogSearch, ContextTracks, Search


def format_time(seconds: int) -> str:
    minutes, seconds = divmod(seconds, 60)
    return f"{minutes}:{seconds:02}"


class NowPlaying(Screen[None]):
    BINDINGS = [
        Binding("p", "toggle_playback", "Play/Pause"),
        Binding("n", "send_playback('next')", "Next"),
        Binding("b", "send_playback('previous')", "Previous"),
        Binding("s", "send_playback('seek')", "Restart"),
        Binding("plus", "send_playback('volume_up')", "Volume Up"),
        Binding("minus", "send_playback('volume_down')", "Volume Down"),
        Binding("h", "send_playback('seek_back')", "Seek Back"),
        Binding("l", "send_playback('seek_forward')", "Seek Forward"),
        Binding("S", "send_playback('toggle_shuffle')", "Shuffle"),
        Binding("R", "send_playback('cycle_repeat')", "Repeat"),
        Binding("r", "refresh_spotify", "Connect/Retry"),
        Binding("slash", "open_search", "Search"),
        Binding("L", "open_library", "Library"),
    ]

    def __init__(
        self,
        playback: FakePlayback | LivePlayback,
        search_catalog: CatalogSearch | None = None,
        context_tracks: ContextTracks | None = None,
        artist_releases: ArtistReleases | None = None,
        saved_items: SavedItems | None = None,
    ) -> None:
        super().__init__()
        self.playback = playback
        self.search_catalog = search_catalog
        self.context_tracks = context_tracks
        self.artist_releases = artist_releases
        self.saved_items = saved_items
        self._shown_snapshot = None
        self._shown_position = -1
        self._shown_status = ""
        self._refreshing = False

    def compose(self) -> ComposeResult:
        track = self.playback.track
        with Vertical(id="player"):
            yield Static("spoti-cli", id="header")
            with Vertical(id="artwork"):
                yield Static(
                    "░▒▓████▓▒░\n▓██░▒▒░██▓\n░▒▓████▓▒░",
                    id="artwork-pixels",
                )
                yield Static("Album artwork placeholder", id="artwork-label")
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
            shortcuts = (
                "[p] Play/Pause   [q] Quit"
                if isinstance(self.playback, FakePlayback)
                else (
                    "[p] Play/Pause   [n] Next   [b] Previous\n"
                    "[s] Restart   [h/l] Seek ±5s   [+/-] Volume\n"
                    "[S] Shuffle   [R] Repeat   [r] Connect   [q] Quit"
                )
            )
            if self.search_catalog is not None:
                shortcuts += "\n[/] Search"
            if self.saved_items is not None:
                shortcuts += (
                    "   [L] Library"
                    if self.search_catalog is not None
                    else "\n[L] Library"
                )
            yield Static(shortcuts, id="shortcuts", markup=False)

    def on_resize(self, event: Resize) -> None:
        minimum_height = 20 if isinstance(self.playback, LivePlayback) else 17
        minimum_height += (
            self.search_catalog is not None or self.saved_items is not None
        )
        self.set_class(event.size.height < minimum_height, "compact")

    def on_mount(self) -> None:
        self.refresh_playback()
        self._show_playback_modes()
        self.set_interval(0.25, self.refresh_playback)
        if isinstance(self.playback, LivePlayback):
            self._request_refresh()
            self.set_interval(5, self._request_refresh)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool:
        if action in ("toggle_playback", "send_playback"):
            if isinstance(self.playback, FakePlayback):
                return action == "toggle_playback"
            return self.playback.send is not None
        if action == "refresh_spotify":
            return isinstance(self.playback, LivePlayback)
        if action == "open_search":
            return self.search_catalog is not None
        if action == "open_library":
            return self.saved_items is not None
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

    def action_open_search(self) -> None:
        if isinstance(self.playback, LivePlayback) and self.search_catalog is not None:
            self.app.push_screen(
                Search(
                    self.playback,
                    self.search_catalog,
                    self.context_tracks,
                    self.artist_releases,
                )
            )

    def action_open_library(self) -> None:
        if isinstance(self.playback, LivePlayback) and self.saved_items is not None:
            self.app.push_screen(
                Library(self.playback, self.saved_items, self.context_tracks)
            )

    def _request_refresh(self, interactive: bool = False) -> None:
        if (
            isinstance(self.playback, LivePlayback)
            and not self._refreshing
            and self.app.screen is self
        ):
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
        finally:
            if command is None:
                self._refreshing = False

    def _show_playback_modes(self) -> None:
        if not isinstance(self.playback, LivePlayback):
            return
        snapshot = self.playback.snapshot
        volume = shuffle = repeat = "—"
        if snapshot:
            if snapshot.volume is not None:
                volume = f"{snapshot.volume}%"
            if snapshot.shuffle is not None:
                shuffle = "On" if snapshot.shuffle else "Off"
            if snapshot.repeat is not None:
                repeat = snapshot.repeat.title()
        self.query_one("#playback-modes", Static).update(
            f"Vol {volume}  Shuffle {shuffle}  Repeat {repeat}"
        )

    def refresh_playback(self) -> None:
        track = self.playback.track
        if (
            isinstance(self.playback, LivePlayback)
            and self.playback.snapshot is not self._shown_snapshot
        ):
            self._shown_snapshot = self.playback.snapshot
            self.query_one("#track-title", Static).update(track.title if track else "—")
            self.query_one("#track-artist", Static).update(
                track.artist if track else "—"
            )
            self.query_one("#progress", ProgressBar).update(
                total=track.duration if track else 1
            )
            self._shown_position = -1
            self._show_playback_modes()
        status = "▶ Playing" if self.playback.is_playing else "Ⅱ Paused"
        if isinstance(self.playback, LivePlayback) and self.playback.message:
            message = self.playback.message
            status = f"{status} (last known) · {message}" if track else message
        if status != self._shown_status:
            self.query_one("#playback-status", Static).update(status)
            self._shown_status = status

        position = int(self.playback.position)
        if position != self._shown_position:
            self.query_one("#progress", ProgressBar).update(progress=position)
            self.query_one("#playback-time", Static).update(
                f"{format_time(position)} / {format_time(int(track.duration))}"
                if track
                else "— / —"
            )
            self._shown_position = position
