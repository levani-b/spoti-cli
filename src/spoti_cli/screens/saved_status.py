from time import monotonic

# Items can also be saved or removed in other Spotify apps, so trust this briefly.
MAX_AGE = 30
PRESS_GAP = 0.25


class SavedStatus:
    """Which items are in the library, and which are being changed right now."""

    def __init__(self) -> None:
        self._known: dict[str, tuple[bool, float]] = {}
        self._pending: set[str] = set()
        self._last: tuple[str, float] | None = None

    def get(self, uri: str) -> bool | None:
        saved, at = self._known.get(uri, (None, 0.0))
        return saved if monotonic() - at < MAX_AGE else None

    def remember(self, uri: str, saved: bool) -> None:
        self._known[uri] = (saved, monotonic())

    def forget(self, uri: str) -> None:
        self._known.pop(uri, None)

    def begin(self, uri: str) -> bool:
        """Start a change unless this press repeats one that just happened."""
        repeated = (
            self._last is not None
            and self._last[0] == uri
            and monotonic() < self._last[1]
        )
        if uri in self._pending or repeated:
            return False
        self._pending.add(uri)
        return True

    def finish(self, uri: str) -> None:
        self._pending.discard(uri)
        self._last = (uri, monotonic() + PRESS_GAP)
