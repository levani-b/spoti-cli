from collections.abc import Awaitable, Callable

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.message import Message
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option

from ..playback import LivePlayback
from ..spotify.errors import SignInRequired, SpotifyError
from ..spotify.search import LibraryPage, SearchCategory, SearchResult
from .mini_player import MiniPlayer

SavedItems = Callable[[SearchCategory, int], Awaitable[LibraryPage]]
CATEGORIES = (SearchCategory.TRACK, SearchCategory.ALBUM, SearchCategory.PLAYLIST)


class OpenLibraryDetail(Message):
    def __init__(self, category: SearchCategory, result: SearchResult) -> None:
        super().__init__()
        self.category = category
        self.result = result


class Library(Vertical):
    def __init__(
        self,
        playback: LivePlayback,
        saved_items: SavedItems | None,
    ) -> None:
        super().__init__(id="browser-library")
        self.playback = playback
        self.saved_items = saved_items
        self.playlist_rows = OptionList(id="list-playlist")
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
        self._markers: dict[str, int] = {}
        self._playing = False

    def compose(self) -> ComposeResult:
        for category in CATEGORIES:
            with Vertical(id=f"saved-{category}", classes="saved-page"):
                title = (
                    "My Playlists"
                    if category is SearchCategory.PLAYLIST
                    else f"Saved {category.label}"
                )
                yield Static(title, classes="browser-heading")
                if category is SearchCategory.PLAYLIST:
                    yield Static("Select a playlist from the sidebar.")
                else:
                    yield Static(id=f"status-{category}", markup=False)
                    yield OptionList(id=f"list-{category}")

    def rows(self, category: SearchCategory) -> OptionList:
        if category is SearchCategory.PLAYLIST:
            return self.playlist_rows
        return self.query_one(f"#list-{category}", OptionList)

    def activate(self, category: SearchCategory) -> None:
        self.category = category
        for section in CATEGORIES:
            self.query_one(f"#saved-{section}").display = section is category
        self.rows(category).focus()
        if category not in self._visited:
            self.action_more()

    def action_more(self, category: SearchCategory | None = None) -> None:
        category = category or self.category
        offset = self._offsets[category]
        if offset is None or category in self._loading:
            return
        self._visited.add(category)
        self._loading.add(category)
        self._load_page(category, offset)

    @work
    async def _load_page(self, category: SearchCategory, offset: int) -> None:
        status = (
            self.playlist_status
            if category is SearchCategory.PLAYLIST
            else self.query_one(f"#status-{category}", Static)
        )
        label = (
            "playlists"
            if category is SearchCategory.PLAYLIST
            else f"saved {category.label.lower()}"
        )
        status.update(f"Loading {label}…")
        try:
            if self.saved_items is None:
                raise SpotifyError("Spotify library access is unavailable.")
            page = await self.saved_items(category, offset)
        except SpotifyError as error:
            message = str(error)
            if isinstance(error, SignInRequired):
                self.playback.needs_sign_in = True
                message += " Press F2, then r to authorize."
            status.update(message)
            return
        finally:
            self._loading.discard(category)

        self._offsets[category] = page.next_offset
        self._items[category].extend(page.items)
        rows = self.rows(category)
        rows.add_options(self._option(item, category) for item in page.items)
        if not self._items[category]:
            status.update(f"No {label} on the loaded pages.")
        elif page.next_offset is not None:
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

    @staticmethod
    def _option(item: SearchResult, category: SearchCategory) -> Option:
        parts = [item.name]
        if item.byline:
            parts.append(item.byline)
        if category is SearchCategory.ALBUM:
            year = dict(item.metadata).get("Released", "")[:4]
            if len(year) == 4 and year.isdigit():
                parts.append(year)
        elif category is SearchCategory.PLAYLIST:
            count = dict(item.metadata).get("Track count")
            if count is not None:
                parts.append(f"{count} {'track' if count == '1' else 'tracks'}")
        label = " · ".join(parts)
        if not item.uri:
            label += " [unavailable]"
        return Option(Text(f"  {label}"), disabled=not item.uri)

    def on_option_list_option_highlighted(
        self, event: OptionList.OptionHighlighted
    ) -> None:
        self.mark(event.option_list)

    def mark(self, rows: OptionList) -> None:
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
        if category is not SearchCategory.TRACK:
            self.post_message(OpenLibraryDetail(category, result))
        elif not self._playing:
            self._playing = True
            self.query_one("#status-track", Static).update("Starting playback…")
            self.app.run_worker(self._play_track(result.uri))

    async def _play_track(self, uri: str) -> None:
        try:
            accepted = await self.playback.play_track(uri)
            if self.is_mounted and self.app.screen is self.screen:
                self.screen.query_one(MiniPlayer).sync()
                self.query_one("#status-track", Static).update(
                    self.playback.message
                    or ("" if accepted else "Playback unavailable.")
                )
        finally:
            self._playing = False
