from collections.abc import Awaitable, Callable

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.events import Key
from textual.screen import Screen
from textual.widgets import Input, OptionList, Static, Tab, Tabs
from textual.widgets.option_list import Option

from ..playback import LivePlayback
from ..spotify.errors import SignInRequired, SpotifyError
from ..spotify.search import SearchCategory, SearchResult

CatalogSearch = Callable[[str, SearchCategory], Awaitable[list[SearchResult]]]
CATEGORIES = tuple(SearchCategory)


class Search(Screen[None]):
    BINDINGS = [
        Binding("escape", "back", "Back"),
        *(
            Binding(
                str(index), f"category('{category}')", category.label, priority=True
            )
            for index, category in enumerate(CATEGORIES, 1)
        ),
    ]

    def __init__(self, playback: LivePlayback, search_catalog: CatalogSearch) -> None:
        super().__init__()
        self.playback = playback
        self.search_catalog = search_catalog
        self.category = SearchCategory.TRACK
        self._results: list[SearchResult] = []
        self._marked_result: int | None = None
        self._search_id = 0
        self._playing = False
        self._mini_player = ""

    def compose(self) -> ComposeResult:
        with Vertical(id="search-panel"):
            yield Static("spoti-cli / Search", id="search-header")
            yield Tabs(
                *(
                    Tab(f"{index} {category.label}", id=category.value)
                    for index, category in enumerate(CATEGORIES, 1)
                ),
                id="search-tabs",
            )
            yield Input(placeholder="Track name", id="search-query")
            yield Static(
                "Enter a track name to search.", id="search-status", markup=False
            )
            yield OptionList(id="search-results")
            yield Static(
                "[Tab] Focus  [1–4] Category  [↑/↓] Select  [Enter] Open  [Esc] Back",
                id="search-shortcuts",
                markup=False,
            )
            with VerticalScroll(id="search-detail"):
                yield Static(id="detail-metadata", markup=False)
                yield Static(
                    "[Esc] Back to Search", id="detail-shortcuts", markup=False
                )
            yield Static(id="mini-player", markup=False)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool:
        # Digits remain available for names such as 1979 while typing.
        return action != "category" or not isinstance(self.focused, Input)

    def action_category(self, category: str) -> None:
        self.query_one(Tabs).active = category

    def on_tabs_tab_activated(self, event: Tabs.TabActivated) -> None:
        if event.tab.id is None:
            return
        category = SearchCategory(event.tab.id)
        if category is self.category:
            return
        self.category = category
        self.remove_class("show-detail")
        field = self.query_one(Input)
        field.placeholder = f"{category.title()} name"
        self._submit(field.value)

    def action_back(self) -> None:
        if self.has_class("show-detail"):
            self.remove_class("show-detail")
            self.query_one(OptionList).focus()
        else:
            self.app.pop_screen()

    def on_mount(self) -> None:
        self.query_one(Input).focus()
        self._show_playback()
        self.set_interval(0.25, self._show_playback)
        self.set_interval(5, self._poll_playback)

    def on_key(self, event: Key) -> None:
        if event.key == "down" and isinstance(self.focused, Input) and self._results:
            self.query_one(OptionList).focus()
            event.stop()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self._submit(event.value)

    def _submit(self, query: str) -> None:
        self._search_id += 1
        self._results = []
        self._marked_result = None
        self.query_one(OptionList).clear_options()
        self._search(query.strip(), self.category, self._search_id)

    @work(exclusive=True, group="search")
    async def _search(
        self, query: str, category: SearchCategory, search_id: int
    ) -> None:
        if search_id != self._search_id:
            return
        status = self.query_one("#search-status", Static)
        if not query:
            status.update(f"Enter a {category} name to search.")
            return
        status.update("Searching Spotify…")
        try:
            matches = await self.search_catalog(query, category)
        except SpotifyError as error:
            if search_id == self._search_id:
                message = str(error)
                if isinstance(error, SignInRequired):
                    message += " Press Esc, then r to sign in."
                status.update(message)
            return
        if search_id != self._search_id:
            return

        self._results = matches
        results = self.query_one(OptionList)
        results.add_options(Option(self._result_prompt(result)) for result in matches)
        if matches:
            status.update("")
            results.highlighted = 0
            if self.query_one(Input).value.strip() == query:
                results.focus()
        else:
            status.update(f"No {category.label.lower()} found.")

    @staticmethod
    def _result_prompt(result: SearchResult, marked: bool = False) -> Text:
        marker = "> " if marked else "  "
        suffix = f" · {result.byline}" if result.byline else ""
        return Text(f"{marker}{result.name}{suffix}")

    def on_option_list_option_highlighted(
        self, event: OptionList.OptionHighlighted
    ) -> None:
        results = event.option_list
        highlighted = results.highlighted
        if highlighted is None or highlighted == self._marked_result:
            return
        if self._marked_result is not None:
            previous = self._marked_result
            results.replace_option_prompt_at_index(
                previous, self._result_prompt(self._results[previous])
            )
        results.replace_option_prompt_at_index(
            highlighted, self._result_prompt(self._results[highlighted], marked=True)
        )
        self._marked_result = highlighted

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option_index >= len(self._results):
            return
        result = self._results[event.option_index]
        if self.category is not SearchCategory.TRACK:
            self._show_detail(result)
        elif not self._playing and result.uri:
            self._playing = True
            self.query_one("#search-status", Static).update("Starting playback…")
            self.app.run_worker(self._play_track(result.uri, self._search_id))

    def _show_detail(self, result: SearchResult) -> None:
        metadata = [f"{label}: {value}" for label, value in result.metadata]
        lines = [
            self.category.title(),
            result.name,
            "",
            *(metadata or ["No additional metadata available."]),
        ]
        self.query_one("#detail-metadata", Static).update("\n".join(lines))
        self.add_class("show-detail")
        detail = self.query_one("#search-detail", VerticalScroll)
        detail.scroll_home(animate=False)
        detail.focus()

    async def _play_track(self, uri: str, search_id: int) -> None:
        try:
            accepted = await self.playback.play_track(uri)
            if self.app.screen is self:
                self._show_playback()
                if search_id == self._search_id:
                    self.query_one("#search-status", Static).update(
                        self.playback.message
                        or ("" if accepted else "Playback unavailable.")
                    )
        finally:
            self._playing = False

    @work
    async def _poll_playback(self) -> None:
        await self.playback.refresh()
        self._show_playback()

    def _show_playback(self) -> None:
        track = self.playback.track
        if track:
            status = "▶ Playing" if self.playback.is_playing else "Ⅱ Paused"
            label = f"{status} · {track.title} — {track.artist}"
        else:
            label = self.playback.message or "No active playback"
        if label != self._mini_player:
            self.query_one("#mini-player", Static).update(label)
            self._mini_player = label
