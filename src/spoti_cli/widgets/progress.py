from rich.console import Console, ConsoleOptions, RenderResult
from rich.text import Text
from textual.renderables.bar import Bar
from textual.widgets import ProgressBar


class TrackBar(Bar):
    """Heavy elapsed line with a half-cell tip over a thin remainder: ━━━╸────."""

    ELAPSED = "━"
    TIP = "╸"
    REMAINDER = "─"

    def __rich_console__(
        self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        width = self.width or options.max_width
        elapsed = console.get_style(self.highlight_style)
        remainder = console.get_style(self.background_style)
        halves = round(max(0.0, min(self.highlight_range[1], width)) * 2)
        full, tip = divmod(halves, 2)
        bar = Text(self.ELAPSED * full, style=elapsed, end="")
        if tip and full < width:
            bar.append(self.TIP, style=elapsed)
        bar.append(self.REMAINDER * (width - full - tip), style=remainder)
        yield bar


class TrackProgress(ProgressBar):
    """Playback progress drawn as a single terminal line."""

    BAR_RENDERABLE = TrackBar

    def __init__(self, total: float | None = None, *, id: str) -> None:
        super().__init__(total, show_percentage=False, show_eta=False, id=id)
