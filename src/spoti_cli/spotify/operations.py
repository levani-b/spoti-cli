from dataclasses import dataclass, field

from .auth import (
    COLLABORATIVE_SCOPE,
    LIBRARY_MODIFY_SCOPE,
    LIBRARY_SCOPE,
    MODIFY_SCOPE,
    PLAYLIST_EDIT_SCOPES,
    PLAYLIST_PRIVATE_EDIT_SCOPE,
    PLAYLIST_PUBLIC_EDIT_SCOPE,
    PLAYLIST_SCOPE,
    RECENT_SCOPE,
)
from .errors import (
    DeviceDiscoveryUnavailable,
    LibraryWriteUncertain,
    NoActiveDevice,
    PlaybackNotFound,
    PlaybackUncertain,
    PlaylistAccessDenied,
    PlaylistWriteUncertain,
    SpotifyError,
)

Failure = tuple[type[SpotifyError], str]


@dataclass(frozen=True)
class Operation:
    """The permissions a Spotify request needs and how to report its failures."""

    # Used for any status without its own entry. May include {status}.
    failed: str
    scopes: tuple[str, ...] = ()
    permission: str = ""
    # The request never got a response.
    offline: Failure | None = None
    # The server failed, so a write may or may not have been applied.
    server_error: Failure | None = None
    # Failures by Spotify's error reason or by HTTP status.
    errors: dict[str | int, Failure] = field(default_factory=dict)


def _uncertain(kind: type[SpotifyError], message: str) -> dict[str, Failure]:
    return {"offline": (kind, message), "server_error": (kind, message)}


def _denied(message: str) -> dict[str | int, Failure]:
    return {status: (PlaylistAccessDenied, message) for status in (403, 404)}


EDIT_PERMISSION = "Spotify needs permission to edit playlists."
LIBRARY_PERMISSION = "Spotify needs permission to read your saved library."
CREATION_UNCERTAIN = (
    "Spotify could not confirm playlist creation. Check Spotify before trying again."
)
_NOT_ALLOWED = (
    SpotifyError,
    "Spotify does not allow that action on the current device or track.",
)
_REMOVAL_REJECTED = (
    SpotifyError,
    "Spotify rejected the removal. Reopen the playlist and try again.",
)
_TRACKS_FAILED = "Spotify could not load these tracks ({status})."
_TRACKS_OFFLINE = (SpotifyError, "Cannot reach Spotify to load tracks.")
_LIBRARY_OFFLINE = (SpotifyError, "Cannot reach Spotify to load your library.")

READ_PLAYBACK = Operation(
    "Spotify could not return playback information.",
    offline=(
        SpotifyError,
        "Cannot reach Spotify. Playback will retry automatically.",
    ),
    errors={
        403: (
            SpotifyError,
            "Playback access denied. Check Spotify app access and permissions.",
        )
    },
)
CONTROL_PLAYBACK = Operation(
    "Spotify rejected the playback command ({status}).",
    scopes=(MODIFY_SCOPE,),
    permission="Press r to authorize playback controls.",
    offline=(
        PlaybackUncertain,
        "Could not confirm the Spotify command. Playback will refresh.",
    ),
    server_error=(
        PlaybackUncertain,
        "Spotify could not confirm the command. Playback will refresh.",
    ),
    errors={
        "RESTRICTION_VIOLATED": _NOT_ALLOWED,
        "DEVICE_NOT_CONTROLLABLE": _NOT_ALLOWED,
        "NO_ACTIVE_DEVICE": (
            NoActiveDevice,
            "No active Spotify device. Open Spotify and start playback.",
        ),
        403: (
            SpotifyError,
            "Spotify denied the command. Check Premium and device permissions.",
        ),
        404: (
            PlaybackNotFound,
            "Spotify could not find the requested playback device or content (404).",
        ),
    },
)
LIST_DEVICES = Operation(
    "Spotify could not list playback devices ({status}).",
    offline=(
        DeviceDiscoveryUnavailable,
        "Cannot reach Spotify to discover devices.",
    ),
    server_error=(
        DeviceDiscoveryUnavailable,
        "Spotify device discovery is temporarily unavailable.",
    ),
    errors={
        403: (
            SpotifyError,
            "Spotify denied device discovery. Check your app permissions.",
        )
    },
)
SEARCH = Operation(
    "Spotify search failed. Check your app access and retry.",
    offline=(SpotifyError, "Cannot reach Spotify. Submit your search to retry."),
)
READ_RELEASES = Operation(
    "Spotify could not load artist releases ({status}).",
    offline=(SpotifyError, "Cannot reach Spotify to load releases."),
)
READ_ALBUM = Operation(_TRACKS_FAILED, offline=_TRACKS_OFFLINE)
READ_PLAYLIST = Operation(
    _TRACKS_FAILED,
    scopes=(PLAYLIST_SCOPE,),
    permission="Spotify needs permission to read playlist tracks.",
    offline=_TRACKS_OFFLINE,
    errors={
        403: (
            PlaylistAccessDenied,
            "Spotify only provides tracks for playlists you own or collaborate on.",
        ),
        404: (PlaylistAccessDenied, "This Spotify playlist is unavailable."),
    },
)
LIST_PLAYLISTS = Operation(
    "Spotify could not load your playlists ({status}).",
    scopes=(PLAYLIST_SCOPE, COLLABORATIVE_SCOPE),
    permission="Spotify needs permission to list private and collaborative playlists.",
    offline=_LIBRARY_OFFLINE,
    errors={
        403: (
            SpotifyError,
            "Spotify denied playlist access. Check your app permissions.",
        )
    },
)
READ_LIBRARY = Operation(
    "Spotify could not load your saved library ({status}).",
    scopes=(LIBRARY_SCOPE,),
    permission=LIBRARY_PERMISSION,
    offline=_LIBRARY_OFFLINE,
    errors={
        403: (
            SpotifyError,
            "Spotify denied library access. Check your app permissions.",
        )
    },
)
CHECK_LIBRARY = Operation(
    "Spotify could not check saved items ({status}).",
    scopes=(LIBRARY_SCOPE,),
    permission=LIBRARY_PERMISSION,
    offline=(SpotifyError, "Cannot reach Spotify to check saved items."),
)
CHANGE_LIBRARY = Operation(
    "Spotify could not update your library ({status}).",
    scopes=(LIBRARY_MODIFY_SCOPE,),
    permission="Spotify needs permission to save or remove library items.",
    errors={403: (SpotifyError, "Spotify denied changing your library.")},
    **_uncertain(
        LibraryWriteUncertain,
        "Spotify could not confirm the change to your library.",
    ),
)
READ_RECENT = Operation(
    "Spotify could not load listening history ({status}).",
    scopes=(RECENT_SCOPE,),
    permission="Spotify needs permission to read your listening history.",
    offline=(SpotifyError, "Cannot reach Spotify to load listening history."),
    errors={403: (SpotifyError, "Spotify denied access to listening history.")},
)
READ_PROFILE = Operation(
    "Spotify could not identify the signed-in user ({status}).",
    offline=(SpotifyError, "Cannot reach Spotify to identify the signed-in user."),
)
CREATE_PLAYLIST = Operation(
    "Spotify could not create the playlist ({status}).",
    scopes=(PLAYLIST_PRIVATE_EDIT_SCOPE,),
    permission=EDIT_PERMISSION,
    errors={
        403: (
            PlaylistAccessDenied,
            "Spotify denied permission to create this playlist.",
        )
    },
    **_uncertain(PlaylistWriteUncertain, CREATION_UNCERTAIN),
)
ADD_TRACK = Operation(
    "Spotify could not add this track ({status}).",
    scopes=PLAYLIST_EDIT_SCOPES,
    permission=EDIT_PERMISSION,
    errors=_denied("Spotify denied editing this playlist or it is unavailable."),
    **_uncertain(
        PlaylistWriteUncertain,
        "Spotify could not confirm the addition. Check the playlist before trying again.",
    ),
)
REMOVE_TRACK = Operation(
    "Spotify could not remove this track ({status}).",
    scopes=PLAYLIST_EDIT_SCOPES,
    permission=EDIT_PERMISSION,
    errors={
        **_denied("Spotify denied editing this playlist or it is unavailable."),
        **dict.fromkeys((400, 409, 412), _REMOVAL_REJECTED),
    },
    **_uncertain(
        PlaylistWriteUncertain,
        "Spotify could not confirm the removal. Check the playlist before trying again.",
    ),
)
REMOVE_PLAYLIST = Operation(
    "Spotify could not remove the playlist ({status}).",
    scopes=(PLAYLIST_PUBLIC_EDIT_SCOPE,),
    permission=EDIT_PERMISSION,
    errors=_denied(
        "Spotify denied removing this playlist from your library or it is unavailable."
    ),
    **_uncertain(
        PlaylistWriteUncertain,
        "Spotify could not confirm removal from your library. Check Spotify before trying again.",
    ),
)
