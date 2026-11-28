from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.screen import ModalScreen, Screen
from textual.widgets import Static

_ACTION_GROUPS = {
    "Navigation": {
        "open_browser",
        "app.pop_screen",
        "quit",
        "back",
        "cycle_section",
        "library",
        "cursor_up",
        "cursor_down",
        "focus_detail_header",
        "focus_detail_tracks",
        "select",
        "first",
        "last",
        "page_up",
        "page_down",
        "scroll_up",
        "scroll_down",
        "scroll_home",
        "scroll_end",
    },
    "Playback": {"toggle_playback", "send_playback", "play_playlist"},
    "Search": {"focus_search", "category"},
    "Actions": {
        "context_menu",
        "add_to_playlist",
        "create_playlist",
        "remove_from_playlist",
        "toggle_like",
        "remove_open_playlist",
        "connect",
        "refresh_spotify",
    },
}

_KEY_LABELS = {
    "slash": "/",
    "escape": "Esc",
    "tab": "Tab",
    "shift+tab": "Shift+Tab",
    "ctrl+g": "Ctrl+G",
    "up": "↑",
    "down": "↓",
    "enter": "Enter",
    "pageup": "Page Up",
    "pagedown": "Page Down",
    "home": "Home",
    "end": "End",
}


class ShortcutHelp(ModalScreen[None]):
    BINDINGS = [Binding("escape,question_mark", "close", "Close help")]

    def __init__(self, screen: Screen, *, artist_releases: bool = False) -> None:
        super().__init__()
        groups: dict[str, list[tuple[str, str]]] = {
            group: [] for group in _ACTION_GROUPS
        }
        for key, active in screen.active_bindings.items():
            if not active.enabled:
                continue
            binding = active.binding
            action = binding.action.partition("(")[0]
            group = next(
                (name for name, actions in _ACTION_GROUPS.items() if action in actions),
                None,
            )
            description = binding.description
            if action == "add_to_playlist":
                description = "Albums" if artist_releases else "Add to playlist"
            elif artist_releases and binding.action == "send_playback('seek')":
                group, description = "Search", "Singles"
            elif action in {"focus_detail_header", "focus_detail_tracks"}:
                description = "Focus playlist header" if key == "up" else "Focus tracks"
            if artist_releases and action == "add_to_playlist":
                group = "Search"
            if group and description:
                label = _KEY_LABELS.get(key, f"Shift+{key}" if key.isupper() else key)
                groups[group].append((label, description))

        self.contents = Text("[Esc] / [?] Close   [↑/↓] Scroll", style="")
        for group, shortcuts in groups.items():
            if shortcuts:
                self.contents.append(f"\n\n{group}", style="bold")
                for label, description in shortcuts:
                    self.contents.append(f"\n  {label}  {description}")

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="shortcut-help-panel") as panel:
            panel.border_title = "Keyboard shortcuts"
            yield Static(self.contents, id="shortcut-help-text")

    def action_close(self) -> None:
        self.dismiss()
