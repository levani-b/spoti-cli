import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from time import monotonic

from .spotify.errors import PlaybackUncertain, RateLimited, SignInRequired, SpotifyError


class PlaybackCommand(StrEnum):
    TOGGLE = "toggle"
    PLAY = "play"
    PAUSE = "pause"
    NEXT = "next"
    PREVIOUS = "previous"
    RESTART = "seek"
    VOLUME_UP = "volume_up"
    VOLUME_DOWN = "volume_down"
    SEEK_BACK = "seek_back"
    SEEK_FORWARD = "seek_forward"
    TOGGLE_SHUFFLE = "toggle_shuffle"
    CYCLE_REPEAT = "cycle_repeat"
    VOLUME = "volume"
    SHUFFLE = "shuffle"
    REPEAT = "repeat"


@dataclass(frozen=True)
class ContextPlayback:
    uri: str
    position: int | None = None
    track_uri: str | None = None


@dataclass(frozen=True)
class TrackQueue:
    """Tracks to play in order, starting with the first."""

    uris: tuple[str, ...]


PlayTarget = str | ContextPlayback | TrackQueue
PlaybackValue = int | bool | PlayTarget | None
# These don't depend on the current state, so a run of them needs only one refresh.
SKIP_COMMANDS = (PlaybackCommand.NEXT, PlaybackCommand.PREVIOUS)
REPEAT_MODES = {"off": "context", "context": "track", "track": "off"}


@dataclass(frozen=True)
class Track:
    title: str
    artist: str
    duration: float
    uri: str | None = None
    artwork_url: str | None = None


@dataclass(frozen=True)
class PlaybackSnapshot:
    track: Track
    position: float
    is_playing: bool
    device_restricted: bool = False
    disallowed: frozenset[PlaybackCommand] = frozenset()
    volume: int | None = None
    supports_volume: bool = False
    shuffle: bool | None = None
    repeat: str | None = None
    disallowed_repeat: frozenset[str] = frozenset()
    context_uri: str | None = None


class LivePlayback:
    def __init__(
        self,
        fetch: Callable[[], Awaitable[PlaybackSnapshot | None]] | None = None,
        sign_in: Callable[[], Awaitable[None]] | None = None,
        send: Callable[[PlaybackCommand, PlaybackValue], Awaitable[None]] | None = None,
    ) -> None:
        self.fetch = fetch
        self.sign_in = sign_in
        self.send = send
        self.snapshot: PlaybackSnapshot | None = None
        self.message = (
            "Connecting to Spotify…" if fetch else "Set SPOTIFY_CLIENT_ID to connect."
        )
        # Any feature may set this to make r open sign-in. Playback keeps working until
        # one of its own requests needs authorization.
        self.needs_sign_in = False
        self._signed_out = False
        self._measured_at = 0.0
        self._retry_at = 0.0
        self._lock = asyncio.Lock()
        self._needs_refresh = False
        self._waiting: list[PlaybackCommand] = []
        self._skipping = False
        self._pending_plays: dict[PlayTarget, asyncio.Future[bool]] = {}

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
        if self._lock.locked():
            return
        async with self._lock:
            await self._refresh(interactive)

    async def _refresh(self, interactive: bool = False) -> bool:
        if self.fetch is None or monotonic() < self._retry_at:
            return False
        if self._signed_out and not interactive:
            return False
        try:
            if interactive and self.needs_sign_in and self.sign_in is not None:
                await self.sign_in()
                self.needs_sign_in = False
                self._signed_out = False
            self.snapshot = await self.fetch()
            self._measured_at = monotonic()
            self.message = "" if self.snapshot else "No active playback"
            self._needs_refresh = False
            self._skipping = False
            return True
        except SpotifyError as error:
            self._handle_error(error)
            return False

    async def play_track(self, track_uri: PlayTarget) -> bool:
        if pending := self._pending_plays.get(track_uri):
            return await asyncio.shield(pending)
        pending = asyncio.get_running_loop().create_future()
        self._pending_plays[track_uri] = pending
        try:
            accepted = await self.command(PlaybackCommand.PLAY, track_uri=track_uri)
            pending.set_result(accepted)
            return accepted
        finally:
            self._pending_plays.pop(track_uri)
            if not pending.done():
                pending.cancel()

    async def command(
        self,
        command: PlaybackCommand,
        *,
        track_uri: PlayTarget | None = None,
    ) -> bool:
        self._waiting.append(command)
        try:
            await self._lock.acquire()
        finally:
            self._waiting.remove(command)
        try:
            return await self._command(command, track_uri)
        finally:
            self._lock.release()

    async def _command(
        self, command: PlaybackCommand, track_uri: PlayTarget | None
    ) -> bool:
        if self.send is None or self._signed_out or monotonic() < self._retry_at:
            return False
        skipping = self._skipping and command in SKIP_COMMANDS
        if self._needs_refresh and not skipping and not await self._refresh():
            return False
        if command is PlaybackCommand.TOGGLE:
            command = PlaybackCommand.PAUSE if self.is_playing else PlaybackCommand.PLAY
        previous = self.snapshot
        previous_position = self.position
        try:
            command, value = self._command_target(command)
            if track_uri is not None:
                value = track_uri
            if previous and (
                previous.device_restricted
                or (track_uri is None and command in previous.disallowed)
            ):
                raise SpotifyError(
                    "Spotify does not allow that action on the current device or track."
                )
            if (
                command is PlaybackCommand.VOLUME
                and previous
                and value == previous.volume
            ):
                return False
            await self.send(command, value)
        except SpotifyError as error:
            self._skipping = False
            if isinstance(error, PlaybackUncertain):
                self._needs_refresh = True
            self._handle_error(error)
            return False

        self._needs_refresh = True
        self._skipping = (
            command in SKIP_COMMANDS
            and bool(self._waiting)
            and self._waiting[0] in SKIP_COMMANDS
        )
        if self._skipping:
            return True
        if await self._refresh() and self._awaiting_update(
            command, previous, previous_position, value
        ):
            # Spotify can acknowledge a write before its player snapshot catches up.
            await asyncio.sleep(0.25)
            self._needs_refresh = True
            await self._refresh()
        return True

    def _command_target(
        self, command: PlaybackCommand
    ) -> tuple[PlaybackCommand, PlaybackValue]:
        if command not in (
            PlaybackCommand.VOLUME_UP,
            PlaybackCommand.VOLUME_DOWN,
            PlaybackCommand.SEEK_BACK,
            PlaybackCommand.SEEK_FORWARD,
            PlaybackCommand.TOGGLE_SHUFFLE,
            PlaybackCommand.CYCLE_REPEAT,
        ):
            return command, None
        snapshot = self.snapshot
        if snapshot is None:
            raise SpotifyError(
                "No active Spotify playback. Open Spotify and start playback."
            )
        if command in (PlaybackCommand.VOLUME_UP, PlaybackCommand.VOLUME_DOWN):
            if not snapshot.supports_volume or snapshot.volume is None:
                raise SpotifyError(
                    "The current Spotify device does not support volume control."
                )
            step = 5 if command is PlaybackCommand.VOLUME_UP else -5
            return PlaybackCommand.VOLUME, min(100, max(0, snapshot.volume + step))
        if command in (PlaybackCommand.SEEK_BACK, PlaybackCommand.SEEK_FORWARD):
            step = 5000 if command is PlaybackCommand.SEEK_FORWARD else -5000
            # Stay just inside the track so seeking forward cannot advance playback.
            last_ms = max(0, round(snapshot.track.duration * 1000) - 1)
            return PlaybackCommand.RESTART, min(
                last_ms, max(0, int(self.position * 1000) + step)
            )
        if command is PlaybackCommand.TOGGLE_SHUFFLE:
            if snapshot.shuffle is None:
                raise SpotifyError("Spotify did not report the current shuffle state.")
            return PlaybackCommand.SHUFFLE, not snapshot.shuffle
        if snapshot.repeat is None:
            raise SpotifyError("Spotify did not report the current repeat mode.")
        target = REPEAT_MODES[snapshot.repeat]
        changed_modes = {snapshot.repeat, target} - {"off"}
        if changed_modes & snapshot.disallowed_repeat:
            raise SpotifyError("Spotify does not allow that repeat change.")
        return PlaybackCommand.REPEAT, target

    def _awaiting_update(
        self,
        command: PlaybackCommand,
        previous: PlaybackSnapshot | None,
        position: float,
        value: PlaybackValue,
    ) -> bool:
        current = self.snapshot
        if current is None:
            return True
        if command in (PlaybackCommand.PLAY, PlaybackCommand.PAUSE):
            if isinstance(value, ContextPlayback):
                if value.track_uri is None:
                    return not current.is_playing or current.context_uri != value.uri
                return (
                    not current.is_playing
                    or current.track.uri != value.track_uri
                    or current.context_uri not in (None, value.uri)
                    or current.position > 1
                )
            if isinstance(value, TrackQueue):
                value = value.uris[0]
            if command is PlaybackCommand.PLAY and isinstance(value, str):
                return not current.is_playing or current.track.uri != value
            return current.is_playing != (command is PlaybackCommand.PLAY)
        if command is PlaybackCommand.RESTART:
            if previous is not None and current.track != previous.track:
                return False
            target = value / 1000 if isinstance(value, int) else 0
            return abs(current.position - target) > 1
        if command is PlaybackCommand.VOLUME:
            return current.volume != value
        if command is PlaybackCommand.SHUFFLE:
            return current.shuffle != value
        if command is PlaybackCommand.REPEAT:
            return current.repeat != value
        return (
            previous is not None
            and current.track == previous.track
            and current.position >= position - 1
        )

    def _handle_error(self, error: SpotifyError) -> None:
        self.message = str(error)
        if isinstance(error, SignInRequired):
            self.needs_sign_in = True
            self._signed_out = True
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
