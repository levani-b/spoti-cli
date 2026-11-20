from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from time import monotonic

from .spotify.errors import RateLimited, SignInRequired, SpotifyError


@dataclass(frozen=True)
class Track:
    title: str
    artist: str
    duration: float


@dataclass(frozen=True)
class PlaybackSnapshot:
    track: Track
    position: float
    is_playing: bool


class LivePlayback:
    def __init__(
        self,
        fetch: Callable[[], Awaitable[PlaybackSnapshot | None]] | None = None,
        sign_in: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self.fetch = fetch
        self.sign_in = sign_in
        self.snapshot: PlaybackSnapshot | None = None
        self.message = (
            "Connecting to Spotify…" if fetch else "Set SPOTIFY_CLIENT_ID to connect."
        )
        self.needs_sign_in = False
        self._measured_at = 0.0
        self._retry_at = 0.0

    @property
    def track(self) -> Track | None:
        return self.snapshot.track if self.snapshot else None

    @property
    def is_playing(self) -> bool:
        return self.snapshot is not None and self.snapshot.is_playing

    @property
    def position(self) -> float:
        if self.snapshot is None:
            return 0.0
        elapsed = monotonic() - self._measured_at if self.is_playing else 0.0
        return min(self.snapshot.track.duration, self.snapshot.position + elapsed)

    async def refresh(self, interactive: bool = False) -> None:
        if self.fetch is None or monotonic() < self._retry_at:
            return
        if self.needs_sign_in and not interactive:
            return
        try:
            if self.needs_sign_in and self.sign_in is not None:
                await self.sign_in()
                self.needs_sign_in = False
            self.snapshot = await self.fetch()
            self._measured_at = monotonic()
            self.message = "" if self.snapshot else "No active playback"
        except SignInRequired as error:
            self.needs_sign_in = True
            self.snapshot = None
            self.message = str(error)
        except SpotifyError as error:
            self.message = str(error)
            if isinstance(error, RateLimited):
                self._retry_at = monotonic() + error.retry_after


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
