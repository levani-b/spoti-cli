from math import ceil

from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Input, Static

from ..spotify.client import SpotifyClient
from ..spotify.errors import (
    PlaylistWriteUncertain,
    RateLimited,
    SignInRequired,
    SpotifyError,
)
from ..spotify.search import SearchResult


class CreatePlaylist(ModalScreen[SearchResult | None]):
    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, client: SpotifyClient) -> None:
        super().__init__()
        self.client = client
        self._submitting = False
        self._uncertain = False

    def compose(self) -> ComposeResult:
        with Vertical(id="create-playlist-dialog") as dialog:
            dialog.border_title = "Create Playlist"
            yield Input(placeholder="Playlist name (required)", id="playlist-name")
            yield Input(placeholder="Description (optional)", id="playlist-description")
            yield Checkbox(
                "Public playlist (unchecked is private)", id="playlist-public"
            )
            yield Static("", id="create-playlist-status", markup=False)
            with Horizontal():
                yield Button("Create", id="create-playlist-confirm")
                yield Button("Cancel", id="create-playlist-cancel")

    def on_mount(self) -> None:
        self.query_one("#playlist-name", Input).focus()

    def action_cancel(self) -> None:
        if not self._submitting:
            self.dismiss(None)

    @on(Input.Submitted)
    @on(Button.Pressed, "#create-playlist-confirm")
    def _submit(self) -> None:
        if self._submitting or self._uncertain:
            return
        name_field = self.query_one("#playlist-name", Input)
        status = self.query_one("#create-playlist-status", Static)
        name = name_field.value.strip()
        if not name:
            status.update("Enter a playlist name.")
            name_field.focus()
            return
        description = self.query_one("#playlist-description", Input)
        public = self.query_one(Checkbox)
        self._submitting = True
        status.update("Creating playlist…")
        self.query_one("#create-playlist-confirm", Button).disabled = True
        self.query_one("#create-playlist-cancel", Button).disabled = True
        self._create(name, description.value, public.value)

    @on(Button.Pressed, "#create-playlist-cancel")
    def _cancel_button(self) -> None:
        self.action_cancel()

    @work
    async def _create(self, name: str, description: str, public: bool) -> None:
        try:
            playlist = await self.client.create_playlist(
                name, description, public=public
            )
        except SpotifyError as error:
            self._submitting = False
            self._uncertain = isinstance(error, PlaylistWriteUncertain)
            message = str(error)
            if isinstance(error, SignInRequired):
                self.app.playback.needs_sign_in = True
                message += " Return to Now Playing and press r to authorize."
            if isinstance(error, RateLimited):
                message = f"Spotify rate limit reached. Try again in {ceil(error.retry_after)} seconds."
            self.query_one("#create-playlist-status", Static).update(message)
            self.query_one(
                "#create-playlist-confirm", Button
            ).disabled = self._uncertain
            self.query_one("#create-playlist-cancel", Button).disabled = False
        else:
            self.dismiss(playlist)
