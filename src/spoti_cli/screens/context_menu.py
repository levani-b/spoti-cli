from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option

from .track_list import PlayingRows


class ContextMenu(ModalScreen[str | None]):
    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, title: str, actions: tuple[str, ...]) -> None:
        super().__init__()
        self.item_title = title
        self.actions = actions

    def compose(self) -> ComposeResult:
        with Vertical(id="context-menu-panel") as panel:
            panel.border_title = "Actions"
            yield Static(
                " ".join(self.item_title.split()), id="context-menu-item", markup=False
            )
            yield PlayingRows(
                *(Option(Text(f"  {action}"), id=action) for action in self.actions),
                id="context-menu-actions",
                compact=True,
            )

    def on_mount(self) -> None:
        rows = self.query_one(OptionList)
        rows.highlighted = 0
        rows.focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option.id)

    def action_cancel(self) -> None:
        self.dismiss(None)
