from math import isfinite
from time import monotonic
from urllib.parse import parse_qs, urlsplit

import httpx

from ..playback import (
    REPEAT_MODES,
    ContextPlayback,
    PlaybackCommand,
    PlaybackSnapshot,
    PlaybackValue,
    Track,
)
from .auth import SpotifyAuth
from .errors import PlaybackUncertain, RateLimited, SignInRequired, SpotifyError
from .search import (
    LibraryPage,
    ReleaseGroup,
    ReleasePage,
    SearchCategory,
    SearchResult,
    TrackPage,
    parse_context_track,
    parse_result,
    parse_saved_item,
)

PLAYER_URL = "https://api.spotify.com/v1/me/player"
SEARCH_URL = "https://api.spotify.com/v1/search"
ALBUMS_URL = "https://api.spotify.com/v1/albums/"
ARTISTS_URL = "https://api.spotify.com/v1/artists/"
MY_PLAYLISTS_URL = "https://api.spotify.com/v1/me/playlists"
RECENT_URL = "https://api.spotify.com/v1/me/player/recently-played"
RECENT_LIMIT = 29
SAVED_URLS = {
    SearchCategory.TRACK: "https://api.spotify.com/v1/me/tracks",
    SearchCategory.ALBUM: "https://api.spotify.com/v1/me/albums",
    SearchCategory.PLAYLIST: MY_PLAYLISTS_URL,
}
PLAYLISTS_URL = "https://api.spotify.com/v1/playlists/"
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
        self._retry_at = 0.0
        self._rate_limit_message = ""

    async def get_computer_device_ids(self) -> set[str]:
        response = await self._api_request("GET", f"{PLAYER_URL}/devices")
        try:
            devices = response.json()["devices"]
            if not isinstance(devices, list):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise SpotifyError("Spotify returned an invalid device list.") from None
        return {
            identifier
            for device in devices
            if isinstance(device, dict)
            and str(device.get("type", "")).lower() == "computer"
            and device.get("is_restricted") is not True
            and isinstance(identifier := device.get("id"), str)
            and identifier
        }

    async def search(self, query: str, category: SearchCategory) -> list[SearchResult]:
        term = f"track:{query}" if category is SearchCategory.TRACK else query
        response = await self._api_request(
            "GET", SEARCH_URL, {"q": term, "type": category, "limit": 10}
        )
        try:
            items = response.json()[f"{category}s"]["items"]
            if not isinstance(items, list):
                raise ValueError
            return [
                result
                for item in items
                if (result := parse_result(category, item)) is not None
            ]
        except (KeyError, TypeError, ValueError, OverflowError):
            raise SpotifyError("Spotify returned invalid search results.") from None

    async def get_playback(self) -> PlaybackSnapshot | None:
        response = await self._api_request("GET", PLAYER_URL)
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
                context_uri=(data.get("context") or {}).get("uri"),
            )
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
            raise SpotifyError(
                "Spotify returned invalid playback information."
            ) from None

    async def get_artist_releases(
        self, uri: str, group: ReleaseGroup, offset: int = 0
    ) -> ReleasePage:
        prefix = "spotify:artist:"
        identifier = uri.removeprefix(prefix)
        if not uri.startswith(prefix) or not (
            identifier.isascii() and identifier.isalnum()
        ):
            raise SpotifyError("Spotify did not provide a usable artist ID.")
        response = await self._api_request(
            "GET",
            f"{ARTISTS_URL}{identifier}/albums",
            {"include_groups": group, "limit": 10, "offset": offset},
        )
        items, next_offset = self._read_page(response, offset, "release list")
        releases = [
            result
            for item in items
            if (result := parse_result(SearchCategory.ALBUM, item)) is not None
        ]
        return ReleasePage(releases, next_offset)

    async def get_saved_items(
        self, category: SearchCategory, offset: int
    ) -> LibraryPage:
        if category is SearchCategory.RECENT:
            return await self._get_recently_played()
        response = await self._api_request(
            "GET", SAVED_URLS[category], {"limit": 20, "offset": offset}
        )
        entries, next_offset = self._read_page(response, offset, "saved library page")
        return LibraryPage(
            [
                item
                for entry in entries
                if (item := parse_saved_item(category, entry)) is not None
            ],
            next_offset,
        )

    async def _get_recently_played(self) -> LibraryPage:
        response = await self._api_request("GET", RECENT_URL, {"limit": RECENT_LIMIT})
        try:
            entries = response.json()["items"]
            if not isinstance(entries, list):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise SpotifyError("Spotify returned invalid listening history.") from None
        results = []
        seen = set()
        for entry in entries[:RECENT_LIMIT]:
            result = parse_saved_item(SearchCategory.TRACK, entry)
            if result is None:
                continue
            played_at = entry.get("played_at")
            if isinstance(played_at, str) and result.uri is not None:
                identity = (played_at, result.uri)
                if identity in seen:
                    continue
                seen.add(identity)
            results.append(result)
        return LibraryPage(results, None)

    async def get_context_tracks(self, uri: str, offset: int = 0) -> TrackPage:
        prefix, kind, identifier = (uri.split(":") + ["", ""])[:3]
        if (
            prefix != "spotify"
            or kind not in ("album", "playlist")
            or not (
                identifier.isascii()
                and identifier.isalnum()
                and uri == f"spotify:{kind}:{identifier}"
            )
        ):
            raise SpotifyError("Spotify did not provide a usable album or playlist ID.")
        playlist = kind == "playlist"
        url = (
            f"{PLAYLISTS_URL}{identifier}/items"
            if playlist
            else f"{ALBUMS_URL}{identifier}/tracks"
        )
        response = await self._api_request("GET", url, {"limit": 20, "offset": offset})
        items, next_offset = self._read_page(response, offset, "track list")
        total = response.json().get("total")
        return TrackPage(
            [
                parse_context_track(item, position, playlist)
                for position, item in enumerate(items, offset)
            ],
            next_offset,
            total if type(total) is int and total >= 0 else None,
        )

    @staticmethod
    def _read_page(
        response: httpx.Response, offset: int, label: str
    ) -> tuple[list, int | None]:
        try:
            data = response.json()
            items = data["items"]
            if not isinstance(items, list):
                raise ValueError
            next_offset = None
            if next_page := data.get("next"):
                next_offset = int(parse_qs(urlsplit(next_page).query)["offset"][0])
                if next_offset <= offset:
                    raise ValueError
            return items, next_offset
        except (AttributeError, IndexError, KeyError, TypeError, ValueError):
            raise SpotifyError(f"Spotify returned an invalid {label}.") from None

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
        params = (
            {param: value}
            if param is not None and isinstance(value, (int, str))
            else None
        )
        body = None
        if command is PlaybackCommand.PLAY:
            if isinstance(value, ContextPlayback):
                body = {"context_uri": value.uri}
                if value.position is not None:
                    body["offset"] = {"position": value.position}
            elif isinstance(value, str):
                body = {"uris": [value]}
        await self._api_request(method, f"{PLAYER_URL}/{command}", params, body)

    async def _api_request(
        self,
        method: str,
        url: str,
        params: dict[str, int | bool | str] | None = None,
        body: dict[str, object] | None = None,
    ) -> httpx.Response:
        if (remaining := self._retry_at - monotonic()) > 0:
            raise RateLimited(remaining, self._rate_limit_message)
        modify = method != "GET"
        read_playlist = method == "GET" and url.startswith(PLAYLISTS_URL)
        list_playlists = url == MY_PLAYLISTS_URL
        read_library = url in SAVED_URLS.values() and not list_playlists
        token = await self.auth.access_token(
            modify=modify,
            read_playlist=read_playlist,
            read_library=read_library,
            list_playlists=list_playlists,
            read_recent=url == RECENT_URL,
        )
        response = await self._request(method, url, token, params, body)
        if response.status_code == 401:
            token = await self.auth.access_token(
                rejected=token,
                modify=modify,
                read_playlist=read_playlist,
                read_library=read_library,
                list_playlists=list_playlists,
                read_recent=url == RECENT_URL,
            )
            response = await self._request(method, url, token, params, body)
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
            error = (
                RateLimited(max(delay, 60), "Spotify Development Mode quota exhausted.")
                if reason == "QUOTA_EXCEEDED"
                else RateLimited(delay)
            )
            self._retry_at = monotonic() + error.retry_after
            self._rate_limit_message = str(error)
            raise error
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
        if url == SEARCH_URL:
            raise SpotifyError(
                "Spotify search failed. Check your app access and retry."
            )
        if read_playlist and response.status_code == 403:
            if (
                "insufficient_scope"
                in response.headers.get("WWW-Authenticate", "").lower()
            ):
                raise SignInRequired(
                    "Spotify needs permission to read playlist tracks."
                )
            raise SpotifyError(
                "Spotify only provides tracks for playlists you own or collaborate on."
            )
        if url == RECENT_URL:
            if response.status_code == 403:
                if (
                    "insufficient_scope"
                    in response.headers.get("WWW-Authenticate", "").lower()
                ):
                    raise SignInRequired(
                        "Spotify needs permission to read your listening history."
                    )
                raise SpotifyError("Spotify denied access to listening history.")
            raise SpotifyError(
                f"Spotify could not load listening history ({response.status_code})."
            )
        if list_playlists or read_library:
            resource = "your playlists" if list_playlists else "your saved library"
            if response.status_code == 403:
                if (
                    "insufficient_scope"
                    in response.headers.get("WWW-Authenticate", "").lower()
                ):
                    raise SignInRequired(
                        f"Spotify needs permission to read {resource}."
                    )
                access = "playlist" if list_playlists else "library"
                raise SpotifyError(
                    f"Spotify denied {access} access. Check your app permissions."
                )
            raise SpotifyError(
                f"Spotify could not load {resource} ({response.status_code})."
            )
        if url.startswith(ARTISTS_URL):
            raise SpotifyError(
                f"Spotify could not load artist releases ({response.status_code})."
            )
        if read_playlist or url.startswith(ALBUMS_URL):
            raise SpotifyError(
                f"Spotify could not load these tracks ({response.status_code})."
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
        body: dict[str, object] | None,
    ) -> httpx.Response:
        try:
            return await self.http.request(
                method,
                url,
                params=params,
                json=body,
                headers={"Authorization": f"Bearer {token}"},
            )
        except httpx.RequestError:
            if method != "GET":
                raise PlaybackUncertain(
                    "Could not confirm the Spotify command. Playback will refresh."
                ) from None
            if url == RECENT_URL:
                raise SpotifyError(
                    "Cannot reach Spotify. Press m to retry loading listening history."
                ) from None
            if url in SAVED_URLS.values():
                raise SpotifyError(
                    "Cannot reach Spotify. Press m to retry loading your library."
                ) from None
            if url.startswith(ARTISTS_URL):
                raise SpotifyError(
                    "Cannot reach Spotify. Press m to retry loading releases."
                ) from None
            if url.startswith((ALBUMS_URL, PLAYLISTS_URL)):
                raise SpotifyError(
                    "Cannot reach Spotify. Press m to retry loading tracks."
                ) from None
            message = (
                "Cannot reach Spotify. Submit your search to retry."
                if url == SEARCH_URL
                else "Cannot reach Spotify. Playback will retry automatically."
            )
            raise SpotifyError(message) from None
