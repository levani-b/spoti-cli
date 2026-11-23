from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Static

from ..spotify.client import SpotifyClient
from ..spotify.errors import SignInRequired, SpotifyError
from ..spotify.search import ContextTrack


class RemoveTrack(ModalScreen[int | None]):
    BINDINGS = [Binding("escape", "cancel", "Cancel")]
    DEFAULT_CSS = """
    RemoveTrack { align: center middle; background: $background 50%; }
    #remove-dialog {
        width: 62; max-width: 100%; height: auto;
        border: double $accent; padding: 0 1;
    }
    #remove-dialog Static { height: auto; }
    #remove-dialog Horizontal { height: 3; }
    """

    def __init__(
        self,
        client: SpotifyClient,
        playlist_uri: str,
        name: str,
        track: ContextTrack,
        snapshot: str,
    ) -> None:
        super().__init__()
        self.client = client
        self.playlist_uri = playlist_uri
        self.playlist_name = name
        self.track = track
        self.snapshot = snapshot
        self._submitting = False

    def compose(self) -> ComposeResult:
        with Vertical(id="remove-dialog") as dialog:
            dialog.border_title = "Remove from playlist"
            yield Static(
                f"{self.track.result.name}\nPlaylist: {self.playlist_name}\n"
                "This removes the entry from the Spotify playlist. Saved tracks are unaffected.",
                markup=False,
            )
            yield Static("", id="remove-status", markup=False)
            with Horizontal():
                yield Button("Confirm", id="remove-confirm")
                yield Button("Cancel", id="remove-cancel")

    def on_mount(self) -> None:
        self.query_one("#remove-confirm", Button).focus()

    def action_cancel(self) -> None:
        if not self._submitting:
            self.dismiss(None)

    @on(Button.Pressed)
    def submit(self, event: Button.Pressed) -> None:
        if event.button.id == "remove-cancel":
            self.action_cancel()
        elif not self._submitting and not event.button.disabled:
            self._submitting = True
            event.button.disabled = True
            self.query_one("#remove-cancel", Button).disabled = True
            self.query_one("#remove-status", Static).update("Removing track…")
            self._remove()

    @work
    async def _remove(self) -> None:
        try:
            total = await self.client.remove_playlist_entry(
                self.playlist_uri,
                self.track.result.uri or "",
                self.track.position,
                self.snapshot,
            )
        except SpotifyError as error:
            self._submitting = False
            message = str(error)
            if isinstance(error, SignInRequired):
                self.app.playback.needs_sign_in = True
                message += " Return to Now Playing and press r to authorize."
            self.query_one("#remove-status", Static).update(message)
            cancel = self.query_one("#remove-cancel", Button)
            cancel.disabled = False
            cancel.focus()
        else:
            self.dismiss(total)
