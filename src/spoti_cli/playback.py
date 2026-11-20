from collections.abc import Callable
from dataclasses import dataclass
from time import monotonic


@dataclass(frozen=True)
class Track:
    title: str
    artist: str
    duration: int


class FakePlayback:
    """Simulate one track using a clock independent of screen refreshes."""

    track = Track("Midnight Relay", "Signal Archive", 224)

    def __init__(self, clock: Callable[[], float] = monotonic) -> None:
        self._clock = clock
        self._elapsed = 0.0
        self._started_at: float | None = None

    @property
    def is_playing(self) -> bool:
        return self._started_at is not None and self.position < self.track.duration

    @property
    def position(self) -> float:
        if self._started_at is None:
            return self._elapsed
        elapsed = self._elapsed + (self._clock() - self._started_at)
        return min(self.track.duration, elapsed)

    def toggle(self) -> None:
        position = self.position
        if self._started_at is not None and position < self.track.duration:
            self._elapsed = position
            self._started_at = None
        else:
            self._elapsed = position if position < self.track.duration else 0.0
            self._started_at = self._clock()
