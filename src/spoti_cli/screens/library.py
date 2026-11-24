from collections.abc import Awaitable, Callable

from rich.segment import Segment
from rich.style import Style
from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.message import Message
from textual.strip import Strip
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option

from ..playback import LivePlayback
from ..spotify.errors import SignInRequired, SpotifyError
from ..spotify.search import ContextTrack, LibraryPage, SearchCategory, SearchResult
from .mini_player import MiniPlayer
from .track_list import (
    PagedOptionList,
    TrackColumns,
    TrackList,
    option_index,
)

SavedItems = Callable[[SearchCategory, int], Awaitable[LibraryPage]]
CATEGORIES = (
    SearchCategory.TRACK,
    SearchCategory.ALBUM,
    SearchCategory.PLAYLIST,
    SearchCategory.RECENT,
)
LABELS = {
    SearchCategory.TRACK: "Liked Songs",
    SearchCategory.ALBUM: "Saved Albums",
    SearchCategory.PLAYLIST: "My Playlists",
    SearchCategory.RECENT: "Recently Played",
}
TRACK_CATEGORIES = (SearchCategory.TRACK, SearchCategory.RECENT)


ACTIVE_STYLE = Style(color="#edbc75", bold=True)


class SidebarRows(OptionList):
    active_index: int | None = None

    def set_active(self, index: int | None) -> None:
        if index != self.active_index:
            self.active_index = index
            self.refresh()

    def render_line(self, y: int) -> Strip:
        strip = super().render_line(y)
        if self.active_index is not None and option_index(strip) == self.active_index:
            return Strip(
                Segment.apply_style(strip, post_style=ACTIVE_STYLE), strip.cell_length
            )
        return strip


class OpenLibraryDetail(Message):
    def __init__(
        self, category: SearchCategory, result: SearchResult, index: int
    ) -> None:
        super().__init__()
        self.category = category
        self.result = result
        self.index = index


class Library(Vertical):
    class PageFinished(Message):
        def __init__(self, category: SearchCategory) -> None:
            super().__init__()
            self.category = category

    def __init__(
        self,
        playback: LivePlayback,
        saved_items: SavedItems | None,
    ) -> None:
        super().__init__(id="browser-library")
        self.playback = playback
        self.saved_items = saved_items
        self.playlist_rows = SidebarRows(id="list-playlist", compact=True)
        self.playlist_status = Static(id="status-playlist", markup=False)
        self.category = SearchCategory.TRACK
        self._items: dict[SearchCategory, list[SearchResult]] = {
            category: [] for category in CATEGORIES
        }
        self._offsets: dict[SearchCategory, int | None] = {
            category: 0 for category in CATEGORIES
        }
        self._visited: set[SearchCategory] = set()
        self._loading: set[SearchCategory] = set()
        self._failed: set[SearchCategory] = set()
        self._markers: dict[str, int] = {}
        self._playing = False
        self._refresh_playlists_pending = False
        self._removed_playlist_uris: set[str] = set()
        self._unsaved_uris: set[str] = set()
        self._saved_dirty: set[SearchCategory] = set()
        self._saved_revision = {
            category: 0 for category in (SearchCategory.TRACK, SearchCategory.ALBUM)
        }

    def compose(self) -> ComposeResult:
        for category in CATEGORIES:
            with Vertical(id=f"saved-{category}", classes="saved-page"):
                yield Static(LABELS[category], classes="browser-heading")
                if category is SearchCategory.PLAYLIST:
                    yield Static("Select a playlist from the sidebar.")
                else:
                    yield Static(id=f"status-{category}", markup=False)
                    if category in TRACK_CATEGORIES:
                        yield Static(
                            TrackColumns("Song", "Artist", "Length"),
                            id="liked-columns"
                            if category is SearchCategory.TRACK
                            else "recent-columns",
                            classes="track-columns",
                        )
                        yield TrackList(id=f"list-{category}")
                    else:
                        yield OptionList(id=f"list-{category}")

    def rows(self, category: SearchCategory) -> OptionList:
        if category is SearchCategory.PLAYLIST:
            return self.playlist_rows
        return self.query_one(f"#list-{category}", OptionList)

    def activate(self, category: SearchCategory) -> bool:
        self.category = category
        for section in CATEGORIES:
            self.query_one(f"#saved-{section}").display = section is category
        if category not in self._visited or category in self._saved_dirty:
            self.action_more()
        return category in self._loading

    def selected_album(self) -> SearchResult | None:
        rows = self.rows(SearchCategory.ALBUM)
        index = rows.highlighted
        items = self._items[SearchCategory.ALBUM]
        return items[index] if index is not None and index < len(items) else None

    def saved_item_changed(
        self, category: SearchCategory, uri: str, saved: bool
    ) -> None:
        self._saved_revision[category] += 1
        if saved:
            self._unsaved_uris.discard(uri)
            self._saved_dirty.add(category)
            return

        self._unsaved_uris.add(uri)
        rows = self.rows(category)
        items = self._items[category]
        index = next((i for i, item in enumerate(items) if item.uri == uri), None)
        if index is None:
            return
        if isinstance(rows, TrackList):
            items.pop(index)
            rows.remove_track(index)
        else:
            self._replace_saved_items(category, [*items[:index], *items[index + 1 :]])
        if self._offsets[category] is not None:
            self._offsets[category] -= 1
        if not self._items[category]:
            self.query_one(f"#status-{category}", Static).update(
                f"No saved {category.label.lower()} on the loaded pages."
            )

    def action_more(self, category: SearchCategory | None = None) -> None:
        category = category or self.category
        reload_saved = category in self._saved_dirty
        offset = 0 if reload_saved else self._offsets[category]
        if offset is None or category in self._loading:
            return
        self._visited.add(category)
        self._loading.add(category)
        self._failed.discard(category)
        self._load_page(category, offset, reload_saved)

    def refresh_playlists(self, created: SearchResult | None = None) -> None:
        category = SearchCategory.PLAYLIST
        if created is not None:
            self._append_playlists([created])
        if category in self._loading:
            self._refresh_playlists_pending = True
            return
        self._refresh_playlists_pending = False
        self._offsets[category] = 0
        self.action_more(category)

    def _append_playlists(self, items: list[SearchResult]) -> None:
        category = SearchCategory.PLAYLIST
        existing = self._items[category]
        seen = {item.uri or item for item in existing}
        additions = []
        for item in items:
            identity = item.uri or item
            if item.uri not in self._removed_playlist_uris and identity not in seen:
                seen.add(identity)
                additions.append(item)
        existing.extend(additions)
        self.playlist_rows.add_options(
            self._option(item, category) for item in additions
        )

    def playlist_index(self, uri: str | None) -> int | None:
        return (
            next(
                (
                    index
                    for index, item in enumerate(self._items[SearchCategory.PLAYLIST])
                    if item.uri == uri
                ),
                None,
            )
            if uri
            else None
        )

    def highlighted_playlist(self) -> SearchResult | None:
        rows = self.playlist_rows
        if rows.highlighted is None:
            return None
        option = rows.get_option_at_index(rows.highlighted)
        if option.disabled or (index := self.playlist_index(option.id)) is None:
            return None
        return self._items[SearchCategory.PLAYLIST][index]

    def remove_playlist(self, uri: str) -> None:
        index = self.playlist_index(uri)
        if index is None:
            return
        category = SearchCategory.PLAYLIST
        items = self._items[category]
        rows = self.playlist_rows
        selected = rows.highlighted
        active = rows.active_index
        scroll = rows.scroll_y
        self._removed_playlist_uris.add(uri)
        items.pop(index)
        self._markers.pop(rows.id, None)
        rows.clear_options()
        rows.add_options(self._option(item, category) for item in items)
        if selected is not None:
            selected -= selected > index
        nearest = selected if selected is not None else index
        rows.highlighted = min(
            (i for i, option in enumerate(rows.options) if not option.disabled),
            key=lambda i: abs(i - nearest),
            default=None,
        )
        rows.set_active(
            None if active is None or active == index else active - (active > index)
        )
        rows.scroll_to(y=scroll, animate=False, immediate=True)
        if not items:
            self.playlist_status.update("No playlists on the loaded pages.")
        if category in self._loading or self._offsets[category] is not None:
            self.refresh_playlists()

    def on_paged_option_list_near_end(self, event: PagedOptionList.NearEnd) -> None:
        category = self.category
        if (
            self.display
            and category in TRACK_CATEGORIES
            and category not in self._failed
            and event.loaded_count == self.rows(category).option_count
        ):
            self.action_more(category)

    def more_or_retry(self) -> None:
        if (
            self.category not in TRACK_CATEGORIES
            or self.category in self._failed
            or self.category in self._saved_dirty
        ):
            self.action_more()

    @work
    async def _load_page(
        self, category: SearchCategory, offset: int, reload_saved: bool
    ) -> None:
        revision = self._saved_revision.get(category)
        status = (
            self.playlist_status
            if category is SearchCategory.PLAYLIST
            else self.query_one(f"#status-{category}", Static)
        )
        label = {
            SearchCategory.PLAYLIST: "playlists",
            SearchCategory.RECENT: "recently played tracks",
        }.get(category, f"saved {category.label.lower()}")
        status.update(f"Loading {label}…")
        try:
            if self.saved_items is None:
                raise SpotifyError("Spotify library access is unavailable.")
            page = await self.saved_items(category, offset)
        except SpotifyError as error:
            self._failed.add(category)
            message = str(error)
            if isinstance(error, SignInRequired):
                self.playback.needs_sign_in = True
                message += " Press Ctrl+G, then r to authorize."
            status.update(f"{message} [m] Retry")
            self.post_message(self.PageFinished(category))
            return
        finally:
            self._loading.discard(category)
            if category is SearchCategory.PLAYLIST and self._refresh_playlists_pending:
                self.call_later(self.refresh_playlists)

        if revision is not None:
            if revision != self._saved_revision[category]:
                if self.display and self.category is category:
                    self.action_more(category)
                return
            page = LibraryPage(
                [item for item in page.items if item.uri not in self._unsaved_uris],
                page.next_offset,
            )
            if reload_saved:
                self._replace_saved_items(category, page.items)
                self._saved_dirty.discard(category)

        self._offsets[category] = page.next_offset
        start = len(self._items[category])
        rows = self.rows(category)
        if category is SearchCategory.PLAYLIST:
            self._append_playlists(page.items)
        elif not reload_saved:
            self._items[category].extend(page.items)
        if isinstance(rows, TrackList) and not reload_saved:
            rows.append_tracks(
                [
                    ContextTrack(index, item, item.duration_ms)
                    for index, item in enumerate(page.items, start)
                ]
            )
        elif (
            not reload_saved
            and not isinstance(rows, TrackList)
            and category is not SearchCategory.PLAYLIST
        ):
            rows.add_options(self._option(item, category) for item in page.items)
        if not self._items[category]:
            status.update(f"No {label} on the loaded pages.")
        elif page.next_offset is not None and category not in TRACK_CATEGORIES:
            status.update("More items available. Press m to load.")
        else:
            status.update("")
        if (
            rows.highlighted is None
            or rows.get_option_at_index(rows.highlighted).disabled
        ):
            rows.highlighted = next(
                (
                    index
                    for index, option in enumerate(rows.options)
                    if not option.disabled
                ),
                None,
            )

        self.post_message(self.PageFinished(category))

    def _replace_saved_items(
        self, category: SearchCategory, items: list[SearchResult]
    ) -> None:
        rows = self.rows(category)
        selected = rows.highlighted
        previous = self._items[category]
        uri = (
            previous[selected].uri
            if selected is not None and selected < len(previous)
            else None
        )
        scroll = rows.scroll_y
        self._items[category] = items
        if isinstance(rows, TrackList):
            rows.reset()
            rows.append_tracks(
                [
                    ContextTrack(index, item, item.duration_ms)
                    for index, item in enumerate(items)
                ]
            )
        else:
            self._markers.pop(rows.id, None)
            rows.clear_options()
            rows.add_options(self._option(item, category) for item in items)
        if selected is not None and items:
            rows.highlighted = next(
                (i for i, item in enumerate(items) if item.uri and item.uri == uri),
                min(selected, len(items) - 1),
            )
            if not isinstance(rows, TrackList):
                self.mark(rows)
            rows.scroll_to(y=scroll, animate=False, immediate=True)

    @staticmethod
    def _option(item: SearchResult, category: SearchCategory) -> Option:
        if category is SearchCategory.PLAYLIST:
            return Option(
                Text(f"  {' '.join(item.name.split())}"),
                id=item.uri,
                disabled=not item.uri,
            )
        parts = [item.name]
        if item.byline:
            parts.append(item.byline)
        if category is SearchCategory.ALBUM:
            year = dict(item.metadata).get("Released", "")[:4]
            if len(year) == 4 and year.isdigit():
                parts.append(year)
        label = " · ".join(parts)
        if not item.uri:
            label += " [unavailable]"
        return Option(Text(f"  {label}"), disabled=not item.uri)

    def on_option_list_option_highlighted(
        self, event: OptionList.OptionHighlighted
    ) -> None:
        self.mark(event.option_list)

    def mark(self, rows: OptionList) -> None:
        if isinstance(rows, TrackList):
            return
        highlighted = rows.highlighted
        previous = self._markers.get(rows.id)
        if highlighted is None or highlighted == previous:
            return
        if previous is not None:
            prompt = str(rows.get_option_at_index(previous).prompt)
            rows.replace_option_prompt_at_index(previous, Text(f"  {prompt[2:]}"))
        prompt = str(rows.get_option_at_index(highlighted).prompt)
        rows.replace_option_prompt_at_index(highlighted, Text(f"> {prompt[2:]}"))
        self._markers[rows.id] = highlighted

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.select(self.category, event.option_index)

    def select(self, category: SearchCategory, index: int) -> None:
        if index >= len(self._items[category]):
            return
        result = self._items[category][index]
        if not result.uri:
            return
        if category in (SearchCategory.ALBUM, SearchCategory.PLAYLIST):
            self.post_message(OpenLibraryDetail(category, result, index))
        elif not self._playing:
            self._playing = True
            self.query_one(f"#status-{category}", Static).update("Starting playback…")
            self.app.run_worker(self._play_track(result.uri, category))

    async def _play_track(self, uri: str, category: SearchCategory) -> None:
        try:
            accepted = await self.playback.play_track(uri)
            if self.is_mounted and self.app.screen is self.screen:
                self.screen.query_one(MiniPlayer).sync()
                self.query_one(f"#status-{category}", Static).update(
                    self.playback.message
                    or ("" if accepted else "Playback unavailable.")
                )
        finally:
            self._playing = False
