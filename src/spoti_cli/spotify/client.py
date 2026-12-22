import asyncio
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
    TrackQueue,
)
from .auth import (
    PLAYLIST_EDIT_SCOPES,
    PLAYLIST_PRIVATE_EDIT_SCOPE,
    PLAYLIST_PUBLIC_EDIT_SCOPE,
    SpotifyAuth,
)
from .desktop import STARTUP_DISCOVERY_WINDOW, DesktopDiscovery
from .errors import (
    DeviceDiscoveryUnavailable,
    LibraryWriteUncertain,
    NoActiveDevice,
    PlaybackNotFound,
    PlaybackUncertain,
    PlaylistAccessDenied,
    PlaylistWriteUncertain,
    RateLimited,
    SignInRequired,
    SpotifyError,
)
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
DEVICES_URL = f"{PLAYER_URL}/devices"
RECOVERY_DELAYS = (0, 0.5, 1, 2, 3)
SEARCH_URL = "https://api.spotify.com/v1/search"
ALBUMS_URL = "https://api.spotify.com/v1/albums/"
ARTISTS_URL = "https://api.spotify.com/v1/artists/"
CREATION_UNCERTAIN = (
    "Spotify could not confirm playlist creation. Check Spotify before trying again."
)
MY_PLAYLISTS_URL = "https://api.spotify.com/v1/me/playlists"
LIBRARY_URL = "https://api.spotify.com/v1/me/library"
LIBRARY_CONTAINS_URL = f"{LIBRARY_URL}/contains"
LIBRARY_WRITE_UNCERTAIN = "Spotify could not confirm the change to your library."
LIBRARY_CHECK_LIMIT = 40
REMOVAL_UNCERTAIN = "Spotify could not confirm removal from your library. Check Spotify before trying again."
PROFILE_URL = "https://api.spotify.com/v1/me"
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
    def __init__(
        self,
        http: httpx.AsyncClient,
        auth: SpotifyAuth,
        *,
        desktop: DesktopDiscovery | None = None,
    ) -> None:
        self.http = http
        self.auth = auth
        self.desktop = desktop
        self._retry_at = 0.0
        self._rate_limit_message = ""

    async def get_computer_device_ids(self) -> set[str]:
        return self._computer_ids(await self._available_devices())

    async def _available_devices(self) -> list[dict[str, object]]:
        response = await self._api_request("GET", DEVICES_URL)
        try:
            devices = response.json()["devices"]
            if not isinstance(devices, list) or not all(
                isinstance(device, dict) for device in devices
            ):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise SpotifyError("Spotify returned an invalid device list.") from None
        return devices

    @staticmethod
    def _computer_ids(devices: list[dict[str, object]]) -> set[str]:
        return {
            identifier
            for device in devices
            if str(device.get("type", "")).lower() == "computer"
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
            album = item.get("album")
            images = album.get("images") if isinstance(album, dict) else None
            artwork_url = (
                next(
                    (
                        url
                        for image in reversed(images)
                        if isinstance(image, dict)
                        and isinstance(url := image.get("url"), str)
                        and url.startswith("https://")
                    ),
                    None,
                )
                if isinstance(images, list)
                else None
            )
            return PlaybackSnapshot(
                Track(title, artist, duration, item.get("uri"), artwork_url),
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

    @staticmethod
    def _validate_library_uris(uris: list[str]) -> None:
        for uri in uris:
            prefix, _, identifier = uri.rpartition(":")
            if prefix not in ("spotify:track", "spotify:album") or not (
                identifier.isascii() and identifier.isalnum()
            ):
                raise SpotifyError(
                    "Spotify did not provide a usable track or album URI."
                )

    async def check_saved_items(self, uris: list[str]) -> dict[str, bool]:
        self._validate_library_uris(uris)
        saved = {}
        for offset in range(0, len(uris), LIBRARY_CHECK_LIMIT):
            batch = uris[offset : offset + LIBRARY_CHECK_LIMIT]
            response = await self._api_request(
                "GET", LIBRARY_CONTAINS_URL, {"uris": ",".join(batch)}
            )
            try:
                flags = response.json()
                if not isinstance(flags, list) or not all(
                    type(flag) is bool for flag in flags
                ):
                    raise ValueError
                saved.update(zip(batch, flags, strict=True))
            except ValueError:
                raise SpotifyError(
                    "Spotify returned invalid saved item information."
                ) from None
        return saved

    async def set_item_saved(self, uri: str, saved: bool) -> None:
        self._validate_library_uris([uri])
        await self._api_request(
            "PUT" if saved else "DELETE",
            LIBRARY_URL,
            {"uris": uri},
            modify_library=True,
        )

    async def get_playlist_owner_id(self) -> str:
        return (await self._get_playlist_profile(edit=True))[0]

    async def get_playlist_owner_name(self, owner_id: str) -> str:
        profile_id, display_name = await self._get_playlist_profile()
        return display_name if owner_id == profile_id else ""

    async def _get_playlist_profile(self, *, edit: bool = False) -> tuple[str, str]:
        response = await self._api_request("GET", PROFILE_URL, edit_profile=edit)
        try:
            profile = response.json()
            identifier = profile["id"]
            if not isinstance(identifier, str) or not identifier:
                raise ValueError
            display_name = profile.get("display_name")
            return identifier, display_name.strip() if isinstance(
                display_name, str
            ) else ""
        except (KeyError, TypeError, ValueError):
            raise SpotifyError("Spotify did not return your user ID.") from None

    async def get_editable_playlists(self, owner_id: str, offset: int) -> LibraryPage:
        response = await self._api_request(
            "GET", MY_PLAYLISTS_URL, {"limit": 20, "offset": offset}
        )
        items, next_offset = self._read_page(response, offset, "playlist page")
        editable = []
        for item in items:
            result = parse_result(SearchCategory.PLAYLIST, item)
            if result is None or not result.uri:
                continue
            url = self._playlist_items_url(result.uri)
            if url is None:
                continue
            owner = item.get("owner")
            owned = isinstance(owner, dict) and owner.get("id") == owner_id
            if not owned:
                if item.get("collaborative") is not True:
                    continue
                try:
                    # Spotify limits item access to owners and collaborators.
                    await self._api_request("GET", url, {"limit": 1})
                except PlaylistAccessDenied:
                    continue
            editable.append(result)
        return LibraryPage(editable, next_offset)

    @staticmethod
    def _playlist_items_url(uri: str) -> str | None:
        prefix = "spotify:playlist:"
        identifier = uri.removeprefix(prefix)
        if uri.startswith(prefix) and identifier.isascii() and identifier.isalnum():
            return f"{PLAYLISTS_URL}{identifier}/items"
        return None

    async def add_track_to_playlist(self, playlist_uri: str, track_uri: str) -> None:
        url = self._playlist_items_url(playlist_uri)
        identifier = track_uri.removeprefix("spotify:track:")
        if (
            not track_uri.startswith("spotify:track:")
            or not identifier.isascii()
            or not identifier.isalnum()
        ):
            raise SpotifyError("This track is unavailable for adding to a playlist.")
        if url is None:
            raise PlaylistAccessDenied("This Spotify playlist is unavailable.")
        await self._api_request("POST", url, body={"uris": [track_uri]})

    async def create_playlist(
        self, name: str, description: str = "", *, public: bool = False
    ) -> SearchResult:
        name = name.strip()
        if not name:
            raise SpotifyError("Enter a playlist name.")
        response = await self._api_request(
            "POST",
            MY_PLAYLISTS_URL,
            body={"name": name, "description": description.strip(), "public": public},
        )
        try:
            playlist = parse_result(SearchCategory.PLAYLIST, response.json())
        except ValueError:
            playlist = None
        if playlist is None or not playlist.uri:
            raise PlaylistWriteUncertain(CREATION_UNCERTAIN)
        return playlist

    async def remove_playlist_from_library(self, playlist_uri: str) -> None:
        if self._playlist_items_url(playlist_uri) is None:
            raise PlaylistAccessDenied("This Spotify playlist is unavailable.")
        await self._api_request("DELETE", LIBRARY_URL, {"uris": playlist_uri})

    async def playlist_removal_snapshot(self, uri: str) -> str:
        url = self._playlist_items_url(uri)
        if url is None:
            raise PlaylistAccessDenied("This Spotify playlist is unavailable.")
        owner_id = await self.get_playlist_owner_id()
        metadata = await self._playlist_removal_metadata(url)
        owner = metadata.get("owner")
        if not (isinstance(owner, dict) and owner.get("id") == owner_id):
            if metadata.get("collaborative") is not True:
                raise PlaylistAccessDenied(
                    "You can only remove tracks from playlists you can edit."
                )
            await self._api_request("GET", url, {"limit": 1})
        return metadata["snapshot_id"]

    async def _playlist_removal_metadata(self, url: str) -> dict:
        response = await self._api_request(
            "GET",
            url.removesuffix("/items"),
            {"fields": "owner(id),collaborative,snapshot_id"},
        )
        try:
            metadata = response.json()
            snapshot = metadata["snapshot_id"]
            if not isinstance(snapshot, str) or not snapshot:
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise SpotifyError("Spotify did not provide a playlist snapshot.") from None
        return metadata

    async def remove_playlist_entry(
        self, uri: str, track_uri: str, position: int, snapshot: str
    ) -> int:
        url = self._playlist_items_url(uri)
        if url is None:
            raise PlaylistAccessDenied("This Spotify playlist is unavailable.")
        track_id = track_uri.removeprefix("spotify:track:")
        if not track_uri.startswith("spotify:track:") or not (
            track_id.isascii() and track_id.isalnum()
        ):
            raise SpotifyError("This track is unavailable for removal.")
        changed = "The playlist changed. Reopen it and select the track again."
        if (await self._playlist_removal_metadata(url))["snapshot_id"] != snapshot:
            raise SpotifyError(changed)

        offset = 0
        selected = False
        matches = 0
        while True:
            response = await self._api_request(
                "GET",
                url,
                {
                    "limit": 50,
                    "offset": offset,
                    "fields": "items(item(uri,linked_from(uri,id))),total,next",
                    "additional_types": "track,episode",
                },
            )
            items, next_offset = self._read_page(response, offset, "playlist items")
            for index, entry in enumerate(items, offset):
                item = (
                    entry.get("item", entry.get("track"))
                    if isinstance(entry, dict)
                    else None
                )
                if not isinstance(item, dict) or not isinstance(item.get("uri"), str):
                    raise SpotifyError("Spotify could not verify every playlist entry.")
                original = item.get("linked_from")
                original_uri = (
                    original.get("uri") if isinstance(original, dict) else None
                )
                if isinstance(original, dict) and not original_uri:
                    if isinstance(original.get("id"), str):
                        original_uri = f"spotify:track:{original['id']}"
                    else:
                        raise SpotifyError(
                            "Spotify could not verify every playlist entry."
                        )
                if track_uri in (item.get("uri"), original_uri):
                    matches += 1
                    selected |= index == position and original_uri in (None, track_uri)
                    if matches > 1:
                        raise SpotifyError(
                            "Spotify cannot safely remove just one copy of this duplicate track."
                        )
            total = offset + len(items)
            if next_offset is None:
                if response.json().get("total") != total:
                    raise SpotifyError(changed)
                break
            if next_offset != total or not items:
                raise SpotifyError(changed)
            offset = next_offset
        if (
            not selected
            or (await self._playlist_removal_metadata(url))["snapshot_id"] != snapshot
        ):
            raise SpotifyError(changed)
        await self._api_request(
            "DELETE", url, body={"items": [{"uri": track_uri}], "snapshot_id": snapshot}
        )
        return total - 1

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
            elif isinstance(value, TrackQueue):
                # Without an offset, Spotify may start on another track of the list.
                body = {"uris": list(value.uris), "offset": {"position": 0}}
            elif isinstance(value, str):
                body = {"uris": [value]}
        url = f"{PLAYER_URL}/{command}"
        try:
            await self._api_request(method, url, params, body)
        except (NoActiveDevice, PlaybackNotFound) as error:
            if (
                self.desktop is None
                or command is not PlaybackCommand.PLAY
                or body is None
            ):
                raise
            device_id = await self._recover_device(self.desktop, error)
            try:
                await self._api_request(method, url, {"device_id": device_id}, body)
            except NoActiveDevice:
                raise SpotifyError(
                    "Spotify could not start playback on the Ubuntu device. Try again when it is ready."
                ) from None

    async def _recover_device(
        self,
        desktop: DesktopDiscovery,
        initial_error: NoActiveDevice | PlaybackNotFound,
    ) -> str:
        last_discovery_error = None
        for delay in RECOVERY_DELAYS:
            if delay:
                await asyncio.sleep(delay)
            try:
                devices = await asyncio.wait_for(self._available_devices(), timeout=2)
            except (DeviceDiscoveryUnavailable, TimeoutError) as error:
                last_discovery_error = error
                continue

            last_discovery_error = None
            if any(device.get("is_active") is True for device in devices):
                if isinstance(initial_error, PlaybackNotFound):
                    raise initial_error
                raise SpotifyError(
                    "Another Spotify device is active. Local playback was left unchanged."
                )
            if any(device.get("is_active") is not False for device in devices):
                raise SpotifyError(
                    "Spotify did not confirm which devices are active. Playback was left unchanged."
                )
            if not desktop.running:
                continue
            named = [
                device
                for device in devices
                if str(device.get("type", "")).lower() == "computer"
                and str(device.get("name", "")).casefold()
                == desktop.hostname.casefold()
            ]
            if named:
                candidates = self._computer_ids(named)
                if not candidates:
                    raise SpotifyError(
                        "The Ubuntu Spotify device is restricted or unavailable."
                    )
            elif desktop.device_id is not None:
                candidates = self._computer_ids(devices) & {desktop.device_id}
            elif (
                desktop.baseline is not None
                and desktop.launched_at is not None
                and monotonic() - desktop.launched_at < STARTUP_DISCOVERY_WINDOW
            ):
                candidates = self._computer_ids(devices) - desktop.baseline
            else:
                candidates = set()
            if len(candidates) > 1:
                raise SpotifyError(
                    "Several Spotify computers are available. Select a device in Spotify and try again."
                )
            if candidates:
                device_id = next(iter(candidates))
                desktop.device_id = device_id
                return device_id
        if last_discovery_error is not None:
            raise SpotifyError(
                "Could not check Spotify devices in time. Try playing again."
            ) from None
        raise SpotifyError(
            "The Ubuntu Spotify device is not available yet. Check Spotify and try again."
        )

    async def _api_request(
        self,
        method: str,
        url: str,
        params: dict[str, int | bool | str] | None = None,
        body: dict[str, object] | None = None,
        *,
        edit_profile: bool = False,
        modify_library: bool = False,
    ) -> httpx.Response:
        if (remaining := self._retry_at - monotonic()) > 0:
            raise RateLimited(remaining, self._rate_limit_message)
        create_playlist = method == "POST" and url == MY_PLAYLISTS_URL
        remove_from_library = (
            method == "DELETE" and url == LIBRARY_URL and not modify_library
        )
        playlist_write = (
            create_playlist
            or remove_from_library
            or (method in ("POST", "DELETE") and url.startswith(PLAYLISTS_URL))
        )
        edit_scopes = PLAYLIST_EDIT_SCOPES if playlist_write or edit_profile else ()
        if create_playlist:
            edit_scopes = (
                PLAYLIST_PUBLIC_EDIT_SCOPE
                if body and body.get("public")
                else PLAYLIST_PRIVATE_EDIT_SCOPE,
            )
        if remove_from_library:
            edit_scopes = (PLAYLIST_PUBLIC_EDIT_SCOPE,)
        modify = method != "GET" and not playlist_write and not modify_library
        read_playlist = method == "GET" and url.startswith(PLAYLISTS_URL)
        list_playlists = method == "GET" and url == MY_PLAYLISTS_URL
        read_library = url == LIBRARY_CONTAINS_URL or (
            method == "GET" and url in SAVED_URLS.values() and not list_playlists
        )
        token = await self.auth.access_token(
            modify=modify,
            read_playlist=read_playlist,
            read_library=read_library,
            modify_library=modify_library,
            list_playlists=list_playlists,
            read_recent=url == RECENT_URL,
            playlist_edit_scopes=edit_scopes,
        )
        response = await self._request(method, url, token, params, body)
        if response.status_code == 401:
            token = await self.auth.access_token(
                rejected=token,
                modify=modify,
                read_playlist=read_playlist,
                read_library=read_library,
                modify_library=modify_library,
                list_playlists=list_playlists,
                read_recent=url == RECENT_URL,
                playlist_edit_scopes=edit_scopes,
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
        if modify_library:
            if response.status_code >= 500:
                raise LibraryWriteUncertain(LIBRARY_WRITE_UNCERTAIN)
            if response.status_code == 403:
                if (
                    "insufficient_scope"
                    in response.headers.get("WWW-Authenticate", "").lower()
                ):
                    raise SignInRequired(
                        "Spotify needs permission to save or remove library items."
                    )
                raise SpotifyError("Spotify denied changing your library.")
            raise SpotifyError(
                f"Spotify could not update your library ({response.status_code})."
            )
        if url == LIBRARY_CONTAINS_URL:
            if (
                response.status_code == 403
                and "insufficient_scope"
                in response.headers.get("WWW-Authenticate", "").lower()
            ):
                raise SignInRequired(
                    "Spotify needs permission to read your saved library."
                )
            raise SpotifyError(
                f"Spotify could not check saved items ({response.status_code})."
            )
        if playlist_write:
            if (
                response.status_code == 403
                and "insufficient_scope"
                in response.headers.get("WWW-Authenticate", "").lower()
            ):
                raise SignInRequired("Spotify needs permission to edit playlists.")
            if remove_from_library:
                if response.status_code >= 500:
                    raise PlaylistWriteUncertain(REMOVAL_UNCERTAIN)
                if response.status_code in (403, 404):
                    raise PlaylistAccessDenied(
                        "Spotify denied removing this playlist from your library or it is unavailable."
                    )
                raise SpotifyError(
                    f"Spotify could not remove the playlist ({response.status_code})."
                )
            if create_playlist:
                if response.status_code >= 500:
                    raise PlaylistWriteUncertain(CREATION_UNCERTAIN)
                if response.status_code == 403:
                    raise PlaylistAccessDenied(
                        "Spotify denied permission to create this playlist."
                    )
                raise SpotifyError(
                    f"Spotify could not create the playlist ({response.status_code})."
                )
            if response.status_code in (403, 404):
                raise PlaylistAccessDenied(
                    "Spotify denied editing this playlist or it is unavailable."
                )
            if method == "DELETE":
                if response.status_code >= 500:
                    raise PlaylistWriteUncertain(
                        "Spotify could not confirm the removal. Check the playlist before trying again."
                    )
                if response.status_code in (400, 409, 412):
                    raise SpotifyError(
                        "Spotify rejected the removal. Reopen the playlist and try again."
                    )
                raise SpotifyError(
                    f"Spotify could not remove this track ({response.status_code})."
                )
            if response.status_code >= 500:
                raise PlaylistWriteUncertain(
                    "Spotify could not confirm the addition. Check the playlist before trying again."
                )
            raise SpotifyError(
                f"Spotify could not add this track ({response.status_code})."
            )
        if url == PROFILE_URL:
            raise SpotifyError(
                f"Spotify could not identify the signed-in user ({response.status_code})."
            )
        if modify:
            if (
                response.status_code == 403
                and "insufficient_scope"
                in response.headers.get("WWW-Authenticate", "").lower()
            ):
                raise SignInRequired("Press r to authorize playback controls.")
            if reason in ("RESTRICTION_VIOLATED", "DEVICE_NOT_CONTROLLABLE"):
                raise SpotifyError(
                    "Spotify does not allow that action on the current device or track."
                )
            if reason == "NO_ACTIVE_DEVICE":
                raise NoActiveDevice(
                    "No active Spotify device. Open Spotify and start playback."
                )
            if response.status_code == 404:
                raise PlaybackNotFound(
                    "Spotify could not find the requested playback device or content (404)."
                )
            if response.status_code == 403:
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
        if url == DEVICES_URL:
            if response.status_code >= 500:
                raise DeviceDiscoveryUnavailable(
                    "Spotify device discovery is temporarily unavailable."
                )
            if response.status_code == 403:
                raise SpotifyError(
                    "Spotify denied device discovery. Check your app permissions."
                )
            raise SpotifyError(
                f"Spotify could not list playback devices ({response.status_code})."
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
            raise PlaylistAccessDenied(
                "Spotify only provides tracks for playlists you own or collaborate on."
            )
        if read_playlist and response.status_code == 404:
            raise PlaylistAccessDenied("This Spotify playlist is unavailable.")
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
            if url == PROFILE_URL:
                raise SpotifyError(
                    "Cannot reach Spotify to identify the signed-in user."
                ) from None
            if method == "POST" and url == MY_PLAYLISTS_URL:
                raise PlaylistWriteUncertain(CREATION_UNCERTAIN) from None
            if (
                url == LIBRARY_URL
                and params
                and str(params.get("uris", "")).startswith(
                    ("spotify:track:", "spotify:album:")
                )
            ):
                raise LibraryWriteUncertain(LIBRARY_WRITE_UNCERTAIN) from None
            if url == LIBRARY_CONTAINS_URL:
                raise SpotifyError(
                    "Cannot reach Spotify to check saved items."
                ) from None
            if method == "DELETE" and url == LIBRARY_URL:
                raise PlaylistWriteUncertain(REMOVAL_UNCERTAIN) from None
            if method == "DELETE" and url.startswith(PLAYLISTS_URL):
                raise PlaylistWriteUncertain(
                    "Spotify could not confirm the removal. Check the playlist before trying again."
                ) from None
            if method == "POST" and url.startswith(PLAYLISTS_URL):
                raise PlaylistWriteUncertain(
                    "Spotify could not confirm the addition. Check the playlist before trying again."
                ) from None
            if method != "GET":
                raise PlaybackUncertain(
                    "Could not confirm the Spotify command. Playback will refresh."
                ) from None
            if url == DEVICES_URL:
                raise DeviceDiscoveryUnavailable(
                    "Cannot reach Spotify to discover devices."
                ) from None
            if url == RECENT_URL:
                raise SpotifyError(
                    "Cannot reach Spotify to load listening history."
                ) from None
            if url in SAVED_URLS.values():
                raise SpotifyError(
                    "Cannot reach Spotify to load your library."
                ) from None
            if url.startswith(ARTISTS_URL):
                raise SpotifyError("Cannot reach Spotify to load releases.") from None
            if url.startswith((ALBUMS_URL, PLAYLISTS_URL)):
                raise SpotifyError("Cannot reach Spotify to load tracks.") from None
            message = (
                "Cannot reach Spotify. Submit your search to retry."
                if url == SEARCH_URL
                else "Cannot reach Spotify. Playback will retry automatically."
            )
            raise SpotifyError(message) from None
