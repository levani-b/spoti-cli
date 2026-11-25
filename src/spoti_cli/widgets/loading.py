from collections.abc import Iterator
from contextlib import contextmanager
from itertools import cycle

from textual.timer import Timer
from textual.widgets import Static


class LoadingStatus(Static):
    """Animate only the status widget while its operation is pending."""

    _loading_timer: Timer | None = None

    @contextmanager
    def loading(self, label: str) -> Iterator[None]:
        self.stop_loading()
        frames = cycle(("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"))

        def tick() -> None:
            self.update(f"{next(frames)} {label}".rstrip())

        tick()
        timer = self.set_interval(0.2, tick)
        self._loading_timer = timer
        try:
            yield
        finally:
            if self._loading_timer is timer:
                self.stop_loading()

    def stop_loading(self) -> None:
        if self._loading_timer is not None:
            self._loading_timer.stop()
            self._loading_timer = None
            self.update("")

    @property
    def is_loading(self) -> bool:
        return self._loading_timer is not None
