class SpotifyError(Exception):
    """An error with a message safe to display in the terminal."""


class SignInRequired(SpotifyError):
    """The user needs to authorize Spoti CLI in their browser."""


class PlaybackUncertain(SpotifyError):
    """Spotify may have applied a command before the connection failed."""


class RateLimited(SpotifyError):
    def __init__(
        self,
        retry_after: float,
        message: str = "Spotify rate limit reached. Refresh will resume automatically.",
    ) -> None:
        super().__init__(message)
        self.retry_after = retry_after
