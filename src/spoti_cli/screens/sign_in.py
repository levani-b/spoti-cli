from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Static


class SignIn(ModalScreen[bool]):
    """Show the sign-in link until Spotify answers. Returns False if cancelled."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel"),
        Binding("c", "copy", "Copy link"),
    ]

    def __init__(self, url: str) -> None:
        super().__init__()
        self.url = url

    def compose(self) -> ComposeResult:
        with Vertical(id="sign-in-dialog") as dialog:
            dialog.border_title = "Connect to Spotify"
            yield Static(
                "Approve access in your web browser. If it didn't open, use this link:"
            )
            yield Static(self.url, id="sign-in-link", markup=False)
            yield Static("[c] Copy link  [Esc] Cancel", id="sign-in-keys", markup=False)

    def action_copy(self) -> None:
        self.app.copy_to_clipboard(self.url)
        self.query_one("#sign-in-keys", Static).update(
            "Link sent to the clipboard, if your terminal allows it.  [Esc] Cancel"
        )

    def action_cancel(self) -> None:
        self.dismiss(False)
