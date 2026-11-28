from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Static

from ..spotify.client import SpotifyClient
from ..spotify.errors import SignInRequired, SpotifyError
from ..spotify.search import ContextTrack


class ConfirmRemoval[Result](ModalScreen[Result | None]):
    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(
        self,
        client: SpotifyClient,
        playlist_uri: str,
        name: str,
        title: str,
        message: str,
        pending: str,
    ) -> None:
        super().__init__()
        self.client = client
        self.playlist_uri = playlist_uri
        self.dialog_title = title
        self.message = f"{name}\n{message}"
        self.pending = pending
        self._submitting = False

    def compose(self) -> ComposeResult:
        with Vertical(id="remove-dialog") as dialog:
            dialog.border_title = self.dialog_title
            yield Static(self.message, markup=False)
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
            self.query_one("#remove-status", Static).update(self.pending)
            self._remove()

    @work
    async def _remove(self) -> None:
        try:
            result = await self._apply_removal()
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
            self.dismiss(result)

    async def _apply_removal(self) -> Result:
        raise NotImplementedError


class RemoveTrack(ConfirmRemoval[int]):
    def __init__(
        self,
        client: SpotifyClient,
        playlist_uri: str,
        name: str,
        track: ContextTrack,
        snapshot: str,
    ) -> None:
        super().__init__(
            client,
            playlist_uri,
            track.result.name,
            "Remove Song from Playlist",
            f"Playlist: {name}\nThis removes the entry from the Spotify playlist. Saved tracks are unaffected.",
            "Removing track…",
        )
        self.track = track
        self.snapshot = snapshot

    async def _apply_removal(self) -> int:
        return await self.client.remove_playlist_entry(
            self.playlist_uri,
            self.track.result.uri or "",
            self.track.position,
            self.snapshot,
        )


class RemovePlaylist(ConfirmRemoval[bool]):
    def __init__(self, client: SpotifyClient, playlist_uri: str, name: str) -> None:
        super().__init__(
            client,
            playlist_uri,
            name,
            "Remove Playlist from Library",
            "This removes the playlist from your Spotify library. It may remain available to other listeners.",
            "Removing playlist from library…",
        )

    async def _apply_removal(self) -> bool:
        await self.client.remove_playlist_from_library(self.playlist_uri)
        return True
