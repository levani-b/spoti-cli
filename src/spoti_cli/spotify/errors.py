class SpotifyError(Exception):
    """An error with a message safe to display in the terminal."""


class SignInRequired(SpotifyError):
    """The user needs to authorize Spoti CLI in their browser."""


class PlaybackUncertain(SpotifyError):
    """Spotify may have applied a command before the connection failed."""


class NoActiveDevice(SpotifyError):
    """Spotify explicitly reported that it has no active playback device."""


class PlaybackNotFound(SpotifyError):
    """A playback request returned a 404 without an explicit device reason."""


class DeviceDiscoveryUnavailable(SpotifyError):
    """A temporary error prevented reading available devices."""


class PlaylistAccessDenied(SpotifyError):
    """The playlist is unavailable or the user lacks access to it."""


class PlaylistWriteUncertain(SpotifyError):
    """Spotify may have applied a playlist change before the request failed."""


class LibraryWriteUncertain(SpotifyError):
    """Spotify may have changed whether the song is saved."""


class RateLimited(SpotifyError):
    def __init__(
        self,
        retry_after: float,
        message: str = "Spotify rate limit reached. Refresh will resume automatically.",
    ) -> None:
        super().__init__(message)
        self.retry_after = retry_after
