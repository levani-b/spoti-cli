from dataclasses import dataclass
from enum import StrEnum


class SearchCategory(StrEnum):
    TRACK = "track"
    ARTIST = "artist"
    ALBUM = "album"
    PLAYLIST = "playlist"
    RECENT = "recent"

    @property
    def label(self) -> str:
        return f"{self.title()}s"


@dataclass(frozen=True)
class SearchResult:
    name: str
    byline: str = ""
    uri: str | None = None
    metadata: tuple[tuple[str, str], ...] = ()
    duration_ms: int | None = None
    owner_id: str | None = None


@dataclass(frozen=True)
class ContextTrack:
    position: int
    result: SearchResult
    duration_ms: int | None = None


@dataclass(frozen=True)
class TrackPage:
    tracks: list[ContextTrack]
    next_offset: int | None
    total: int | None = None


class ReleaseGroup(StrEnum):
    ALBUM = "album"
    SINGLE = "single"

    @property
    def label(self) -> str:
        return f"{self.title()}s"


@dataclass(frozen=True)
class ReleasePage:
    releases: list[SearchResult]
    next_offset: int | None


@dataclass(frozen=True)
class LibraryPage:
    items: list[SearchResult]
    next_offset: int | None


def spotify_id(uri: str, kind: str) -> str | None:
    """The ID in a URI such as spotify:track:ID, or None if it is not that kind."""
    prefix = f"spotify:{kind}:"
    identifier = uri.removeprefix(prefix)
    if uri.startswith(prefix) and identifier.isascii() and identifier.isalnum():
        return identifier
    return None


def parse_saved_item(category: SearchCategory, entry: object) -> SearchResult | None:
    if category is SearchCategory.PLAYLIST:
        return parse_result(category, entry)
    if not isinstance(entry, dict) or not isinstance(item := entry.get(category), dict):
        return None
    if category is SearchCategory.ALBUM:
        return parse_result(category, item)
    name = _text(item.get("name"))
    if not name:
        return None
    artists = _names(item.get("artists")) or "Unknown artist"
    album = item.get("album")
    title = _text(album.get("name")) if isinstance(album, dict) else ""
    track = parse_context_track(item, 0, False)
    return SearchResult(
        name,
        artists,
        track.result.uri,
        (("Album", title or "Unknown album"),),
        track.duration_ms,
    )


def parse_result(category: SearchCategory, item: object) -> SearchResult | None:
    if not isinstance(item, dict) or not (name := _text(item.get("name"))):
        return None
    if category is SearchCategory.TRACK:
        uri = _text(item.get("uri"))
        if not uri.startswith("spotify:track:"):
            return None
        return SearchResult(name, _names(item.get("artists")) or "Unknown artist", uri)

    byline = ""
    owner_id = None
    if category is SearchCategory.ARTIST:
        fields = (("Genres", _names(item.get("genres"))),)
    elif category is SearchCategory.ALBUM:
        byline = _names(item.get("artists"))
        count = item.get("total_tracks")
        fields = (
            ("Artist", byline),
            ("Released", _text(item.get("release_date"))),
            ("Type", _text(item.get("album_type")).capitalize()),
            ("Track count", str(count) if type(count) is int and count >= 0 else ""),
        )
    else:
        owner = item.get("owner")
        if isinstance(owner, dict):
            byline = _text(owner.get("display_name"))
            owner_id = _text(owner.get("id")) or None
        summary = item.get("items")
        count = summary.get("total") if isinstance(summary, dict) else None
        if type(count) is not int and isinstance(legacy := item.get("tracks"), dict):
            count = legacy.get("total")
        fields = (
            ("Owner", byline),
            ("Track count", str(count) if type(count) is int and count >= 0 else ""),
            ("Description", _text(item.get("description"))),
        )
    uri = _text(item.get("uri"))
    if not uri and (identifier := _text(item.get("id"))):
        uri = f"spotify:{category}:{identifier}"
    return SearchResult(
        name,
        byline,
        uri or None,
        metadata=tuple((label, value) for label, value in fields if value),
        owner_id=owner_id,
    )


def parse_context_track(item: object, position: int, playlist: bool) -> ContextTrack:
    local = False
    if playlist and isinstance(item, dict):
        local = item.get("is_local") is True
        item = item.get("item", item.get("track"))
    if isinstance(item, dict):
        duration = item.get("duration_ms")
        duration_ms = duration if type(duration) is int and duration >= 0 else None
        result = parse_result(SearchCategory.TRACK, item)
        if (
            result
            and not local
            and item.get("is_local") is not True
            and item.get("is_playable") is not False
            and not item.get("restrictions")
        ):
            return ContextTrack(position, result, duration_ms)
        name = _text(item.get("name")) or "Unavailable item"
        byline = _names(item.get("artists"))
        return ContextTrack(
            position, SearchResult(f"{name} [unavailable]", byline), duration_ms
        )
    return ContextTrack(position, SearchResult("Unavailable item"))


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _names(values: object) -> str:
    if not isinstance(values, list):
        return ""
    return ", ".join(
        name
        for value in values
        if (name := _text(value.get("name") if isinstance(value, dict) else value))
    )
