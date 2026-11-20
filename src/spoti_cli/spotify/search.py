from dataclasses import dataclass
from enum import StrEnum


class SearchCategory(StrEnum):
    TRACK = "track"
    ARTIST = "artist"
    ALBUM = "album"
    PLAYLIST = "playlist"

    @property
    def label(self) -> str:
        return f"{self.title()}s"


@dataclass(frozen=True)
class SearchResult:
    name: str
    byline: str = ""
    uri: str | None = None
    metadata: tuple[tuple[str, str], ...] = ()


def parse_result(category: SearchCategory, item: object) -> SearchResult | None:
    if not isinstance(item, dict) or not (name := _text(item.get("name"))):
        return None
    if category is SearchCategory.TRACK:
        uri = _text(item.get("uri"))
        if not uri.startswith("spotify:track:"):
            return None
        return SearchResult(name, _names(item.get("artists")) or "Unknown artist", uri)

    byline = ""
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
            byline = _text(owner.get("display_name")) or _text(owner.get("id"))
        fields = (("Owner", byline), ("Description", _text(item.get("description"))))
    return SearchResult(
        name, byline, metadata=tuple((label, value) for label, value in fields if value)
    )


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
