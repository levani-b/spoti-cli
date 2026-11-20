from collections.abc import Awaitable, Callable

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.events import Key
from textual.screen import Screen
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from ..playback import LivePlayback, Track
from ..spotify.errors import SignInRequired, SpotifyError

TrackSearch = Callable[[str], Awaitable[list[Track]]]


class Search(Screen[None]):
    BINDINGS = [Binding("escape", "app.pop_screen", "Back")]

    def __init__(self, playback: LivePlayback, search_tracks: TrackSearch) -> None:
        super().__init__()
        self.playback = playback
        self.search_tracks = search_tracks
        self._results: list[Track] = []
        self._marked_result: int | None = None
        self._search_id = 0
        self._playing = False
        self._mini_player = ""

    def compose(self) -> ComposeResult:
        with Vertical(id="search-panel"):
            yield Static("spoti-cli / Track Search", id="search-header")
            yield Input(placeholder="Track name", id="search-query")
            yield Static(
                "Enter a track name to search.", id="search-status", markup=False
            )
            yield OptionList(id="search-results")
            yield Static(
                "[Tab] Focus  [↑/↓] Select  [Enter] Search/Play  [Esc] Back",
                id="search-shortcuts",
                markup=False,
            )
            yield Static(id="mini-player", markup=False)

    def on_mount(self) -> None:
        self.query_one(Input).focus()
        self._show_playback()
        self.set_interval(0.25, self._show_playback)
        self.set_interval(5, self._poll_playback)

    def on_key(self, event: Key) -> None:
        if event.key == "down" and isinstance(self.focused, Input) and self._results:
            self.query_one(OptionList).focus()
            event.stop()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        query = event.value.strip()
        self._search_id += 1
        self._results = []
        self._marked_result = None
        self.query_one(OptionList).clear_options()
        self._search(query, self._search_id)

    @work(exclusive=True, group="search")
    async def _search(self, query: str, search_id: int) -> None:
        status = self.query_one("#search-status", Static)
        if not query:
            status.update("Enter a track name to search.")
            return
        status.update("Searching Spotify…")
        try:
            tracks = await self.search_tracks(query)
        except SpotifyError as error:
            if search_id == self._search_id:
                message = str(error)
                if isinstance(error, SignInRequired):
                    message += " Press Esc, then r to sign in."
                status.update(message)
            return
        if search_id != self._search_id:
            return

        self._results = tracks
        results = self.query_one(OptionList)
        results.add_options(Option(self._result_prompt(track)) for track in tracks)
        if tracks:
            status.update("")
            results.highlighted = 0
            if self.query_one(Input).value.strip() == query:
                results.focus()
        else:
            status.update("No tracks found.")

    @staticmethod
    def _result_prompt(track: Track, marked: bool = False) -> Text:
        marker = "> " if marked else "  "
        return Text(f"{marker}{track.title} · {track.artist}")

    def on_option_list_option_highlighted(
        self, event: OptionList.OptionHighlighted
    ) -> None:
        results = event.option_list
        highlighted = results.highlighted
        if highlighted is None or highlighted == self._marked_result:
            return
        if self._marked_result is not None:
            previous = self._marked_result
            results.replace_option_prompt_at_index(
                previous, self._result_prompt(self._results[previous])
            )
        results.replace_option_prompt_at_index(
            highlighted, self._result_prompt(self._results[highlighted], marked=True)
        )
        self._marked_result = highlighted

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option_index >= len(self._results):
            return
        track = self._results[event.option_index]
        if not self._playing and track.uri:
            self._playing = True
            self.query_one("#search-status", Static).update("Starting playback…")
            self.app.run_worker(self._play_track(track.uri, self._search_id))

    async def _play_track(self, uri: str, search_id: int) -> None:
        try:
            accepted = await self.playback.play_track(uri)
            if self.app.screen is self:
                self._show_playback()
                if search_id == self._search_id:
                    self.query_one("#search-status", Static).update(
                        self.playback.message
                        or ("" if accepted else "Playback unavailable.")
                    )
        finally:
            self._playing = False

    @work
    async def _poll_playback(self) -> None:
        await self.playback.refresh()
        self._show_playback()

    def _show_playback(self) -> None:
        track = self.playback.track
        if track:
            status = "▶ Playing" if self.playback.is_playing else "Ⅱ Paused"
            label = f"{status} · {track.title} — {track.artist}"
        else:
            label = self.playback.message or "No active playback"
        if label != self._mini_player:
            self.query_one("#mini-player", Static).update(label)
            self._mini_player = label
