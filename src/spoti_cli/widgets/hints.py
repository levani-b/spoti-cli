from collections.abc import Callable, Sequence
from dataclasses import dataclass

from textual.content import Content
from textual.events import Resize
from textual.widgets import Static

SEPARATOR = " · "


@dataclass(frozen=True)
class Hint:
    """A footer hint shown while any of its actions is enabled on the screen."""

    key: str
    label: str
    actions: tuple[str, ...] = ()


HintSource = Callable[[set[str]], Sequence[tuple[str, str]]]


class HintBar(Static):
    """One line of key hints, most important first, dropping the rest to fit.

    Hints are read from the screen's enabled bindings, so they follow the
    screen's own ``check_action`` and never wrap.
    """

    def __init__(
        self,
        hints: Sequence[Hint] = (),
        *,
        id: str,
        lead: HintSource | None = None,
    ) -> None:
        super().__init__(id=id)
        self._hints = tuple(hints)
        self._lead = lead
        self._items: tuple[tuple[str, str], ...] = ()
        self._shown: tuple[tuple[str, str], ...] | None = None

    def on_mount(self) -> None:
        self.screen.bindings_updated_signal.subscribe(self, self._bindings_changed)
        # Selection inside a list changes which actions apply without a focus change.
        self.set_interval(0.5, self.sync)
        self.call_after_refresh(self.sync)

    def on_unmount(self) -> None:
        self.screen.bindings_updated_signal.unsubscribe(self)

    def _bindings_changed(self, _screen: object) -> None:
        self.sync()

    def on_resize(self, event: Resize) -> None:
        self._draw()

    def sync(self) -> None:
        if not self.is_mounted or self.app.screen_stack[-1:] != [self.screen]:
            return
        enabled = {
            active.binding.action
            for active in self.screen.active_bindings.values()
            if active.enabled
        }
        items: list[tuple[str, str]] = []
        if self._lead is not None:
            items.extend(self._lead(enabled))
        items.extend(
            (hint.key, hint.label)
            for hint in self._hints
            if not hint.actions or enabled.intersection(hint.actions)
        )
        # The first hint for a key wins, so a contextual meaning replaces the default.
        labels: dict[str, str] = {}
        for key, label in items:
            labels.setdefault(key, label)
        self._items = tuple(labels.items())
        self._draw()

    def _draw(self) -> None:
        width = self.content_size.width
        if not width:
            return
        shown: list[tuple[str, str]] = []
        used = 0
        for key, label in self._items:
            size = len(key) + 1 + len(label) + (len(SEPARATOR) if shown else 0)
            if used + size > width:
                break
            shown.append((key, label))
            used += size
        if tuple(shown) == self._shown:
            return
        self._shown = tuple(shown)
        self.update(
            Content.styled(SEPARATOR, "$text-muted").join(
                Content.assemble((key, "$primary"), " ", (label, "$text-muted"))
                for key, label in shown
            )
        )
