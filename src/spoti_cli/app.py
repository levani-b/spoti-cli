from textual.app import App
from textual.binding import Binding

from .playback import FakePlayback
from .screens.now_playing import NowPlaying


class SpotiApp(App[None]):
    TITLE = "Spoti CLI"
    CSS_PATH = "app.tcss"
    ENABLE_COMMAND_PALETTE = False
    BINDINGS = [Binding("q", "quit", "Quit")]

    def __init__(self, playback: FakePlayback | None = None) -> None:
        super().__init__()
        self.playback = playback if playback is not None else FakePlayback()

    def on_mount(self) -> None:
        self.push_screen(NowPlaying(self.playback))


def main() -> None:
    SpotiApp().run()
