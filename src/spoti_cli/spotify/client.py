from math import isfinite

import httpx

from ..playback import (
    REPEAT_MODES,
    PlaybackCommand,
    PlaybackSnapshot,
    PlaybackValue,
    Track,
)
from .auth import SpotifyAuth
from .errors import PlaybackUncertain, RateLimited, SignInRequired, SpotifyError

PLAYER_URL = "https://api.spotify.com/v1/me/player"
ACTION_NAMES = {
    PlaybackCommand.PLAY: "resuming",
    PlaybackCommand.PAUSE: "pausing",
    PlaybackCommand.NEXT: "skipping_next",
    PlaybackCommand.PREVIOUS: "skipping_prev",
    PlaybackCommand.RESTART: "seeking",
    PlaybackCommand.SHUFFLE: "toggling_shuffle",
}
COMMAND_PARAMS = {
    PlaybackCommand.RESTART: "position_ms",
    PlaybackCommand.VOLUME: "volume_percent",
    PlaybackCommand.SHUFFLE: "state",
    PlaybackCommand.REPEAT: "state",
}


class SpotifyClient:
    def __init__(self, http: httpx.AsyncClient, auth: SpotifyAuth) -> None:
        self.http = http
        self.auth = auth

    async def get_playback(self) -> PlaybackSnapshot | None:
        response = await self._player_request("GET", PLAYER_URL)
        if response.status_code == 204:
            return None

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
            device = data.get("device") or {}
            actions = data.get("actions") or {}
            disallows = actions.get("disallows", actions)
            volume = device.get("volume_percent")
            shuffle = data.get("shuffle_state")
            repeat = data.get("repeat_state")
            return PlaybackSnapshot(
                Track(title, artist, duration, item.get("uri")),
                max(0, min(position, duration)),
                data.get("is_playing") is True,
                device.get("is_restricted") is True,
                frozenset(
                    command
                    for command, name in ACTION_NAMES.items()
                    if disallows.get(name) is True
                ),
                volume=volume if type(volume) is int and 0 <= volume <= 100 else None,
                supports_volume=device.get("supports_volume") is True,
                shuffle=shuffle if isinstance(shuffle, bool) else None,
                repeat=repeat
                if isinstance(repeat, str) and repeat in REPEAT_MODES
                else None,
                disallowed_repeat=frozenset(
                    mode
                    for mode in ("context", "track")
                    if disallows.get(f"toggling_repeat_{mode}") is True
                ),
            )
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
            raise SpotifyError(
                "Spotify returned invalid playback information."
            ) from None

    async def send_command(
        self, command: PlaybackCommand, value: PlaybackValue = None
    ) -> None:
        method = (
            "POST"
            if command in (PlaybackCommand.NEXT, PlaybackCommand.PREVIOUS)
            else "PUT"
        )
        if command is PlaybackCommand.RESTART and value is None:
            value = 0
        param = COMMAND_PARAMS.get(command)
        params = {param: value} if param is not None and value is not None else None
        await self._player_request(method, f"{PLAYER_URL}/{command}", params)

    async def _player_request(
        self, method: str, url: str, params: dict[str, int | bool | str] | None = None
    ) -> httpx.Response:
        modify = method != "GET"
        token = await self.auth.access_token(modify=modify)
        response = await self._request(method, url, token, params)
        if response.status_code == 401:
            token = await self.auth.access_token(rejected=token, modify=modify)
            response = await self._request(method, url, token, params)
        if response.is_success:
            return response
        if response.status_code == 401:
            raise SignInRequired(
                "Spotify rejected the session. Press r to sign in again."
            )

        reason = self._error_reason(response)
        if response.status_code == 429:
            try:
                delay = float(response.headers.get("Retry-After", "30"))
            except ValueError:
                delay = 30
            delay = max(1, delay) if isfinite(delay) else 30
            if reason == "QUOTA_EXCEEDED":
                raise RateLimited(
                    max(delay, 60), "Spotify Development Mode quota exhausted."
                )
            raise RateLimited(delay)
        if modify:
            if response.status_code == 404 or reason == "NO_ACTIVE_DEVICE":
                raise SpotifyError(
                    "No active Spotify device. Open Spotify and start playback."
                )
            if reason in ("RESTRICTION_VIOLATED", "DEVICE_NOT_CONTROLLABLE"):
                raise SpotifyError(
                    "Spotify does not allow that action on the current device or track."
                )
            if response.status_code == 403:
                if (
                    "insufficient_scope"
                    in response.headers.get("WWW-Authenticate", "").lower()
                ):
                    raise SignInRequired("Press r to authorize playback controls.")
                raise SpotifyError(
                    "Spotify denied the command. Check Premium and device permissions."
                )
            if response.status_code >= 500:
                raise PlaybackUncertain(
                    "Spotify could not confirm the command. Playback will refresh."
                )
            raise SpotifyError(
                f"Spotify rejected the playback command ({response.status_code})."
            )
        if response.status_code == 403:
            raise SpotifyError(
                "Playback access denied. Check Spotify app access and permissions."
            )
        raise SpotifyError("Spotify could not return playback information.")

    @staticmethod
    def _error_reason(response: httpx.Response) -> str | None:
        try:
            data = response.json()
            return data.get("reason") or (data.get("error") or {}).get("reason")
        except (ValueError, AttributeError):
            return None

    async def _request(
        self,
        method: str,
        url: str,
        token: str,
        params: dict[str, int | bool | str] | None,
    ) -> httpx.Response:
        try:
            return await self.http.request(
                method, url, params=params, headers={"Authorization": f"Bearer {token}"}
            )
        except httpx.RequestError:
            if method != "GET":
                raise PlaybackUncertain(
                    "Could not confirm the Spotify command. Playback will refresh."
                ) from None
            raise SpotifyError(
                "Cannot reach Spotify. Playback will retry automatically."
            ) from None
