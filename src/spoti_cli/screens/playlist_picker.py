from math import ceil

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.events import Key
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from ..spotify.client import SpotifyClient
from ..spotify.errors import (
    PlaylistWriteUncertain,
    RateLimited,
    SignInRequired,
    SpotifyError,
)
from ..widgets.loading import LoadingStatus
from .track_list import PagedOptionList


class PlaylistPicker(ModalScreen[str | None]):
    BINDINGS = [
        Binding("escape", "cancel", "Cancel"),
        Binding("r", "retry", "Retry"),
    ]

    def __init__(self, client: SpotifyClient, track_uri: str) -> None:
        super().__init__()
        self.client = client
        self.track_uri = track_uri
        self._owner_id: str | None = None
        self._offset: int | None = 0
        self._choices: dict[str, str] = {}
        self._loading = False
        self._load_failed = False
        self._submitting = False
        self._uncertain: set[str] = set()

    def compose(self) -> ComposeResult:
        with Vertical(id="playlist-picker-panel") as panel:
            panel.border_title = "Add to playlist"
            yield Input(placeholder="Filter playlists", id="playlist-picker-filter")
            yield LoadingStatus(id="playlist-picker-status", markup=False)
            rows = PagedOptionList(id="playlist-picker-choices", compact=True)
            rows.show_marker_without_focus = True
            yield rows
            yield Static(
                "[↑/↓] Select  [Enter] Add  [Esc] Cancel",
                id="playlist-picker-keys",
                markup=False,
            )

    def on_mount(self) -> None:
        self.query_one(Input).focus()
        self._request_page()

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool:
        if action == "cancel":
            return not self._submitting
        if action == "retry":
            return self._load_failed and not isinstance(self.focused, Input)
        return True

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_retry(self) -> None:
        self._load_failed = False
        self._request_page()

    def _request_page(self) -> None:
        if (
            self._loading
            or self._load_failed
            or self._offset is None
            or self._submitting
        ):
            return
        self._loading = True
        self._load_page(self._offset)

    @work
    async def _load_page(self, offset: int) -> None:
        try:
            status = self.query_one("#playlist-picker-status", LoadingStatus)
            with status.loading("Loading playlists…"):
                if self._owner_id is None:
                    self._owner_id = await self.client.get_playlist_owner_id()
                page = await self.client.get_editable_playlists(self._owner_id, offset)
        except SpotifyError as error:
            self._load_failed = True
            self._show_error(error, retry=True)
        else:
            self._offset = page.next_offset
            for item in page.items:
                if item.uri:
                    self._choices[item.uri] = item.name
            self._render_choices()
        finally:
            self._loading = False
        if not self._load_failed:
            self._fill_viewport()

    def _render_choices(self) -> None:
        rows = self.query_one(PagedOptionList)
        selected = (
            rows.get_option_at_index(rows.highlighted).id
            if rows.highlighted is not None
            else None
        )
        query = self.query_one(Input).value.strip().casefold()
        matches = [
            (uri, name)
            for uri, name in self._choices.items()
            if query in name.casefold()
        ]
        rows.clear_options()
        rows.add_options(
            Option(Text(f"  {' '.join(name.split())}"), id=uri) for uri, name in matches
        )
        if matches:
            rows.highlighted = next(
                (index for index, (uri, _) in enumerate(matches) if uri == selected), 0
            )
        status = self.query_one("#playlist-picker-status", LoadingStatus)
        if not self._load_failed and not self._submitting and not status.is_loading:
            message = ""
            if not matches and self._offset is None:
                message = (
                    "No matching playlists."
                    if self._choices
                    else "No editable playlists found."
                )
            status.update(message)

    def _fill_viewport(self) -> None:
        rows = self.query_one(PagedOptionList)
        if rows.option_count <= max(1, rows.size.height):
            self._request_page()

    def on_input_changed(self, event: Input.Changed) -> None:
        self._render_choices()
        self._fill_viewport()

    def on_paged_option_list_near_end(self, event: PagedOptionList.NearEnd) -> None:
        if event.loaded_count == self.query_one(PagedOptionList).option_count:
            self._request_page()

    def on_key(self, event: Key) -> None:
        if isinstance(self.focused, Input) and event.key in ("down", "up"):
            self.query_one(PagedOptionList).focus()
            event.stop()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        rows = self.query_one(PagedOptionList)
        if rows.highlighted is not None:
            self._submit(rows.get_option_at_index(rows.highlighted).id)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self._submit(event.option.id)

    def _submit(self, uri: str | None) -> None:
        if uri is None or self._submitting:
            return
        if uri in self._uncertain:
            self.query_one("#playlist-picker-status", Static).update(
                "Check the playlist before trying this addition again."
            )
            return
        self._submitting = True
        self.query_one("#playlist-picker-status", Static).update("Adding track…")
        self._add_track(uri)

    @work
    async def _add_track(self, uri: str) -> None:
        try:
            await self.client.add_track_to_playlist(uri, self.track_uri)
        except SpotifyError as error:
            if isinstance(error, PlaylistWriteUncertain):
                self._uncertain.add(uri)
            self._show_error(error)
        else:
            self.notify(f"Added to {self._choices[uri]}.", timeout=3, markup=False)
            self.dismiss(uri)
            return
        self._submitting = False

    def _show_error(self, error: SpotifyError, *, retry: bool = False) -> None:
        message = str(error)
        if isinstance(error, SignInRequired):
            self.app.playback.needs_sign_in = True
            message += " Press Esc, Ctrl+G, then r to authorize."
        elif isinstance(error, RateLimited):
            message = f"Spotify rate limited this request. Try again in {ceil(error.retry_after)}s."
        if retry and not isinstance(error, SignInRequired):
            message += " [Tab] Focus list, [r] Retry."
        self.query_one("#playlist-picker-status", Static).update(message)
