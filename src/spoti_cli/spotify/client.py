from math import isfinite

import httpx

from ..playback import PlaybackSnapshot, Track
from .auth import SpotifyAuth
from .errors import RateLimited, SignInRequired, SpotifyError

PLAYER_URL = "https://api.spotify.com/v1/me/player"


class SpotifyClient:
    def __init__(self, http: httpx.AsyncClient, auth: SpotifyAuth) -> None:
        self.http = http
        self.auth = auth

    async def get_playback(self) -> PlaybackSnapshot | None:
        token = await self.auth.access_token()
        response = await self._get_player(token)
        if response.status_code == 401:
            response = await self._get_player(
                await self.auth.access_token(rejected=token)
            )
        if response.status_code == 204:
            return None
        if response.status_code == 401:
            raise SignInRequired("Spotify rejected the session. Sign in again.")
        if response.status_code == 403:
            raise SpotifyError(
                "Playback access denied. Check Spotify app access and permissions."
            )
        if response.status_code == 429:
            try:
                is_quota = response.json().get("reason") == "QUOTA_EXCEEDED"
            except (ValueError, AttributeError):
                is_quota = False
            try:
                delay = float(response.headers.get("Retry-After", "30"))
            except ValueError:
                delay = 30
            delay = max(1, delay) if isfinite(delay) else 30
            if is_quota:
                raise RateLimited(
                    max(delay, 60), "Spotify Development Mode quota exhausted."
                )
            raise RateLimited(delay)
        if not response.is_success:
            raise SpotifyError("Spotify could not return playback information.")

        try:
            data = response.json()
            item = data.get("item")
            if item is None:
                return None
            duration = item["duration_ms"] / 1000
            title = item["name"]
            if not isinstance(title, str) or not isfinite(duration) or duration <= 0:
                raise ValueError
            artist = ", ".join(artist["name"] for artist in item.get("artists", []))
            if not artist:
                artist = (item.get("show") or {}).get("publisher") or "Unknown artist"
            position = (data.get("progress_ms") or 0) / 1000
            if not isinstance(artist, str) or not isfinite(position):
                raise ValueError
            return PlaybackSnapshot(
                Track(title, artist, duration),
                max(0, min(position, duration)),
                data.get("is_playing") is True,
            )
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
            raise SpotifyError(
                "Spotify returned invalid playback information."
            ) from None

    async def _get_player(self, token: str) -> httpx.Response:
        try:
            return await self.http.get(
                PLAYER_URL, headers={"Authorization": f"Bearer {token}"}
            )
        except httpx.RequestError:
            raise SpotifyError(
                "Cannot reach Spotify. Playback will retry automatically."
            ) from None
