from collections.abc import Awaitable, Callable

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import Screen
from textual.widgets import OptionList, Static, Tab, Tabs
from textual.widgets.option_list import Option

from ..playback import LivePlayback
from ..spotify.errors import SignInRequired, SpotifyError
from ..spotify.search import LibraryPage, SearchCategory, SearchResult
from .mini_player import MiniPlayer
from .search import ContextTracks, Search

SavedItems = Callable[[SearchCategory, int], Awaitable[LibraryPage]]
CATEGORIES = (SearchCategory.TRACK, SearchCategory.ALBUM, SearchCategory.PLAYLIST)


class Library(Screen[None]):
    BINDINGS = [
        Binding("1", "category('track')", "Saved Tracks"),
        Binding("2", "category('album')", "Saved Albums"),
        Binding("3", "category('playlist')", "My Playlists"),
        Binding("m", "more", "More / Retry"),
        Binding("escape", "app.pop_screen", "Back"),
    ]

    def __init__(
        self,
        playback: LivePlayback,
        saved_items: SavedItems,
        context_tracks: ContextTracks | None,
    ) -> None:
        super().__init__()
        self.playback = playback
        self.saved_items = saved_items
        self.context_tracks = context_tracks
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
        with Vertical(id="search-panel"):
            yield Static("spoti-cli / Library", id="search-header")
            yield Tabs(
                Tab("1 Saved Tracks", id="track"),
                Tab("2 Saved Albums", id="album"),
                Tab("3 My Playlists", id="playlist"),
                id="search-tabs",
            )
            for category in CATEGORIES:
                with Vertical(id=f"saved-{category}", classes="saved-page"):
                    yield Static(id=f"status-{category}", markup=False)
                    yield OptionList(id=f"list-{category}")
            yield Static(
                "[1–3] Category  [↑/↓] Select  [Enter] Open/Play  [m] More/Retry  [Esc] Back",
                id="search-shortcuts",
                markup=False,
            )
            yield MiniPlayer(self.playback)

    def on_mount(self) -> None:
        self._activate(SearchCategory.TRACK)
        self.query_one(MiniPlayer).sync()
        self.set_interval(0.25, self.query_one(MiniPlayer).sync)
        self.set_interval(5, self._poll_playback)

    def action_category(self, category: str) -> None:
        self.query_one(Tabs).active = category

    def on_tabs_tab_activated(self, event: Tabs.TabActivated) -> None:
        if event.tab.id:
            self._activate(SearchCategory(event.tab.id))

    def _activate(self, category: SearchCategory) -> None:
        self.category = category
        for section in CATEGORIES:
            self.query_one(f"#saved-{section}").display = section is category
        self.query_one(f"#list-{category}", OptionList).focus()
        if category not in self._visited:
            self.action_more()

    def action_more(self) -> None:
        category = self.category
        offset = self._offsets[category]
        if offset is None or category in self._loading:
            return
        self._visited.add(category)
        self._loading.add(category)
        self._load_page(category, offset)

    @work
    async def _load_page(self, category: SearchCategory, offset: int) -> None:
        status = self.query_one(f"#status-{category}", Static)
        label = (
            "playlists"
            if category is SearchCategory.PLAYLIST
            else f"saved {category.label.lower()}"
        )
        status.update(f"Loading {label}…")
        try:
            page = await self.saved_items(category, offset)
        except SpotifyError as error:
            message = str(error)
            if isinstance(error, SignInRequired):
                self.playback.needs_sign_in = True
                message += " Press Esc, then r to authorize."
            status.update(message)
            return
        finally:
            self._loading.discard(category)

        self._offsets[category] = page.next_offset
        self._items[category].extend(page.items)
        rows = self.query_one(f"#list-{category}", OptionList)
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
        rows = event.option_list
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
        if event.option_list.id != f"list-{self.category}":
            return
        result = self._items[self.category][event.option_index]
        if not result.uri:
            return
        if self.category is not SearchCategory.TRACK:
            self.app.push_screen(
                Search(
                    self.playback,
                    None,
                    self.context_tracks,
                    initial_detail=(self.category, result),
                )
            )
        elif not self._playing:
            self._playing = True
            self.query_one("#status-track", Static).update("Starting playback…")
            self.app.run_worker(self._play_track(result.uri))

    async def _play_track(self, uri: str) -> None:
        try:
            accepted = await self.playback.play_track(uri)
            if self.is_mounted and self.app.screen is self:
                self.query_one(MiniPlayer).sync()
                self.query_one("#status-track", Static).update(
                    self.playback.message
                    or ("" if accepted else "Playback unavailable.")
                )
        finally:
            self._playing = False

    @work
    async def _poll_playback(self) -> None:
        if self.app.screen is self:
            await self.playback.refresh()
            self.query_one(MiniPlayer).sync()
