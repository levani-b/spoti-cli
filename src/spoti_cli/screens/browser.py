from asyncio import Lock
from collections.abc import Callable
from functools import partial
from time import monotonic

from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.events import Click, Resize
from textual.screen import Screen
from textual.timer import Timer
from textual.widget import Widget
from textual.widgets import Input, OptionList, ProgressBar, Static
from textual.widgets.option_list import Option

from ..playback import LivePlayback, PlaybackCommand, PlayTarget
from ..spotify.auth import (
    COLLABORATIVE_SCOPE,
    LIBRARY_MODIFY_SCOPE,
    LIBRARY_SCOPE,
    MODIFY_SCOPE,
    PLAYLIST_EDIT_SCOPES,
    PLAYLIST_PUBLIC_EDIT_SCOPE,
    PLAYLIST_SCOPE,
)
from ..spotify.errors import LibraryWriteUncertain, SignInRequired, SpotifyError
from ..spotify.search import ContextTrack, SearchCategory, SearchResult
from ..widgets.hints import Hint, HintBar
from ..widgets.progress import TrackProgress
from .context_menu import ContextMenu
from .create_playlist import CreatePlaylist
from .library import Library, OpenLibraryDetail, SavedItems, SidebarRows
from .mini_player import PROGRESS_INTERVAL, MiniPlayer, format_time, progress_sample
from .now_playing import PLAYBACK_BINDINGS
from .playlist_picker import PlaylistPicker
from .remove_track import RemovePlaylist, RemoveTrack
from .search import CATEGORIES, ArtistReleases, CatalogSearch, ContextTracks, Search
from .track_list import (
    PAUSED_EQUALIZER,
    Equalizer,
    PagedOptionList,
    PlayingRows,
    TrackList,
    TrackOption,
)

BROWSER_HINTS = (
    Hint("P", "play playlist", ("play_playlist",)),
    Hint("d", "remove", ("remove_from_playlist",)),
    Hint("a", "add", ("add_to_playlist",)),
    Hint("f", "like", ("toggle_like",)),
    Hint("x", "actions", ("context_menu",)),
    Hint("c", "new playlist", ("create_playlist",)),
    Hint("D", "remove playlist", ("remove_open_playlist",)),
    Hint("1-4", "category", ("category(0)",)),
    Hint("esc", "back", ("back",)),
    Hint("tab", "focus", ("cycle_section(1)",)),
    Hint("/", "search", ("focus_search",)),
    Hint("p", "play/pause", ("toggle_playback",)),
    Hint("n", "next", ("send_playback('next')",)),
    Hint("^g", "player", ("app.pop_screen",)),
    Hint("?", "help", ("shortcut_help",)),
    Hint("q", "quit", ("quit",)),
)
SECTIONS = ("sidebar-search", "sidebar-library", "sidebar-playlists", "browser-content")
SIDEBAR_TARGETS = ("search-query", "browser-sections", "list-playlist")


class Browser(Screen[None]):
    BINDINGS = [
        *PLAYBACK_BINDINGS,
        Binding("ctrl+g", "app.pop_screen", "Now Playing", priority=True),
        Binding("escape", "back", "Back"),
        Binding("tab", "cycle_section(1)", "Next section", priority=True),
        Binding("shift+tab", "cycle_section(-1)", "Previous section", priority=True),
        Binding("slash", "focus_search", "Search"),
        Binding("L", "library", "Library"),
        Binding("r", "connect", "Connect/Retry"),
        Binding("x", "context_menu", "Item actions"),
        Binding("a", "add_to_playlist", "Add to playlist / Albums"),
        Binding("P", "play_playlist", "Play playlist"),
        Binding("c", "create_playlist", "Create playlist"),
        Binding("d", "remove_from_playlist", "Remove song"),
        Binding("f", "toggle_like", "Save / Unsave track or album"),
        Binding("D", "remove_open_playlist", "Remove playlist from library"),
        Binding("up", "focus_detail_header", show=False, priority=True),
        Binding("down", "focus_detail_tracks", show=False, priority=True),
        *(
            Binding(str(index), f"category({index - 1})", category.label, priority=True)
            for index, category in enumerate(CATEGORIES, 1)
        ),
    ]

    def __init__(
        self,
        playback: LivePlayback,
        search_catalog: CatalogSearch | None,
        context_tracks: ContextTracks | None,
        artist_releases: ArtistReleases | None,
        saved_items: SavedItems | None,
    ) -> None:
        super().__init__()
        self.playback = playback
        self.search = Search(playback, search_catalog, context_tracks, artist_releases)
        self.library = Library(playback, saved_items)
        self._preparing_removal = False
        self._owner_detail_id: int | None = None
        self._mode = "search"
        self._detail_from: SearchCategory | None = None
        self._pending_library_focus: SearchCategory | None = None
        self._return_to_search = False
        self._query_timer: Timer | None = None
        self._progress: tuple[float, float] | None = None
        self._playing_uri: str | None = None
        self._equalizer = Equalizer()
        self._equalizer_timer: Timer | None = None
        self._saved: dict[str, bool] = {}
        self._saved_uncertain: set[str] = set()
        self._saved_lock = Lock()
        self._like_pending: set[str] = set()
        self._last_like: tuple[str, float] | None = None

    def compose(self) -> ComposeResult:
        with Horizontal(id="browser-body"):
            with Vertical(id="browser-sidebar"):
                with Vertical(
                    id="sidebar-search", classes="sidebar-section"
                ) as section:
                    section.border_title = "Search"
                    yield Input(placeholder="Search Spotify", id="search-query")
                with Vertical(
                    id="sidebar-library", classes="sidebar-section"
                ) as section:
                    section.border_title = "Library"
                    yield SidebarRows(
                        Option("  Liked Songs", id="track"),
                        Option("  Saved Albums", id="album"),
                        Option("  Recently Played", id="recent"),
                        id="browser-sections",
                        compact=True,
                    )
                with Vertical(
                    id="sidebar-playlists", classes="sidebar-section"
                ) as section:
                    section.border_title = "Playlists"
                    yield self.library.playlist_status
                    yield self.library.playlist_rows
            with Vertical(id="browser-content") as content:
                content.border_title = "Content"
                yield self.search
                yield self.library
        with Vertical(id="browser-footer"):
            with Horizontal(id="browser-now"):
                yield MiniPlayer(self.playback)
                yield Static("", id="browser-time")
            yield TrackProgress(1, id="browser-progress")
            yield HintBar(BROWSER_HINTS, id="browser-keys", lead=self._lead_hints)

    def on_mount(self) -> None:
        for rows in self.query(SidebarRows):
            rows.content_sidebar = self._content_sidebar
        self.library.display = False
        self.watch(self, "focused", self._highlight_focus, init=False)
        self.query_one("#search-query", Input).focus()
        self.set_interval(PROGRESS_INTERVAL, self.sync_playback)
        self._equalizer_timer = self.set_interval(
            1 / 7, self._animate_equalizer, pause=True
        )
        self.sync_playback()
        if self.library.saved_items is not None:
            self.library.request_page(SearchCategory.PLAYLIST)

    def on_screen_resume(self) -> None:
        self.sync_playback()
        self._highlight_focus()
        if isinstance(self.focused, PlayingRows):
            self.focused.refresh()

    def on_screen_suspend(self) -> None:
        if self._equalizer_timer is not None:
            self._equalizer_timer.pause()
        self._pending_library_focus = None
        self.search.pending_detail_focus = False
        self._highlight_section(None)
        if isinstance(self.focused, PlayingRows):
            self.focused.refresh()

    def on_resize(self, event: Resize) -> None:
        width = event.size.width
        self.set_class(width < 90, "compact")
        self.set_class(width < 70, "tight")
        self.set_class(width < 48, "narrow")

    def _lead_hints(self, enabled: set[str]) -> list[tuple[str, str]]:
        """Footer hints for the focused control, ahead of the screen's keys."""
        focused = self.focused
        if isinstance(focused, Input):
            return [("enter", "search"), ("esc", "back")]
        hints = []
        if isinstance(focused, OptionList) and focused.option_count:
            highlighted = (
                focused.get_option_at_index(focused.highlighted)
                if focused.highlighted is not None
                else None
            )
            hints.append(("↑↓", "select"))
            hints.append(
                ("enter", "play" if isinstance(highlighted, TrackOption) else "open")
            )
        if self._browsing_artist():
            hints.extend((("a", "albums"), ("s", "singles")))
        return hints

    def _cancel_query(self) -> bool:
        if self._query_timer is None:
            return False
        self._query_timer.stop()
        self._query_timer = None
        return True

    def _show_search(self) -> None:
        self._mode = "search"
        self.search.display = True
        self.library.display = False
        self._mark_open_item()

    def _mark_open_item(
        self, category: SearchCategory | None = None, playlist_index: int | None = None
    ) -> None:
        sections = self.query_one("#browser-sections", SidebarRows)
        index = next(
            (
                index
                for index, option in enumerate(sections.options)
                if option.id == category
            ),
            None,
        )
        sections.set_active(index)
        self.library.playlist_rows.set_active(playlist_index)

    def _submit(self, value: str) -> None:
        self._query_timer = None
        self.search.submit(value)

    def _show_search_results(self) -> None:
        self._detail_from = None
        if self._mode != "search" or self.search.has_class("show-detail"):
            self.search.clear_detail()
            self._show_search()

    def on_input_changed(self, event: Input.Changed) -> None:
        self._cancel_query()
        self.search.invalidate()
        if not event.value.strip():
            return
        self._show_search_results()
        self._query_timer = self.set_timer(0.35, lambda: self._submit(event.value))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        pending = self._cancel_query()
        if not event.value.strip():
            self.notify("Enter a search term", timeout=2)
            return
        self._show_search_results()
        if pending or self.search.last_query != event.value.strip():
            self._submit(event.value)
        if self.search.results_loading:
            rows = self.search.query_one("#search-results", OptionList)
            self.set_focus(rows, scroll_visible=False)
        else:
            self._focus_section(3)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option_list.id == "browser-sections":
            if event.option.id is not None:
                self._show_library(SearchCategory(event.option.id))
        elif event.option_list.id == "list-playlist":
            self.library.select(SearchCategory.PLAYLIST, event.option_index)

    def on_open_library_detail(self, event: OpenLibraryDetail) -> None:
        self._cancel_query()
        if self._mode != "detail":
            self._return_to_search = self._mode == "search"
        self._detail_from = event.category
        self._mode = "detail"
        self.library.display = False
        self.search.display = True
        self.search.open_detail(event.category, event.result)
        if not self.search.pending_detail_focus and not self._focus_section(3):
            self._focus_section(2 if event.category is SearchCategory.PLAYLIST else 1)
        self._mark_open_item(
            event.category,
            self.library.playlist_index(event.result.uri)
            if event.category is SearchCategory.PLAYLIST
            else None,
        )

    def _show_library(self, category: SearchCategory) -> None:
        self._cancel_query()
        self.search.clear_detail()
        self._detail_from = None
        self._mode = "library"
        self.search.display = False
        self.library.display = True
        self._pending_library_focus = None
        loading = self.library.activate(category)
        self._mark_open_item(category)
        if not self._focus_section(3):
            self._focus_section(2 if category is SearchCategory.PLAYLIST else 1)
            if loading and category is not SearchCategory.PLAYLIST:
                self._pending_library_focus = category

    @on(Library.PageFinished)
    def _on_library_page_finished(self, event: Library.PageFinished) -> None:
        if event.category is SearchCategory.PLAYLIST:
            opened = self.search.opened_playlist()
            if opened is not None:
                self.library.playlist_rows.set_active(
                    self.library.playlist_index(opened[1].uri)
                )
        if event.category is not self._pending_library_focus:
            return
        self._pending_library_focus = None
        if (
            self.library.display
            and self.library.category is event.category
            and self.focused is self.query_one("#browser-sections")
            and self.app.screen_stack[-1:] == [self]
        ):
            self._focus_section(3)

    def action_focus_search(self) -> None:
        self._focus_section(0)

    def action_library(self) -> None:
        self._show_library(self.library.category)

    def action_category(self, index: int) -> None:
        if self._can_switch_search_category():
            self._cancel_query()
            self.search.action_category(CATEGORIES[index].value)

    def _can_switch_search_category(self) -> bool:
        return self._mode == "search" and not isinstance(self.focused, Input)

    def on_paged_option_list_near_end(self, event: PagedOptionList.NearEnd) -> None:
        rows = self.library.playlist_rows
        if event.rows is rows and event.loaded_count == rows.option_count:
            self.library.request_next_page(SearchCategory.PLAYLIST)

    def action_back(self) -> None:
        if self._cancel_query():
            self.search.invalidate()
        if self.search.display and self.search.back():
            if self._mode == "search" and not self.search.has_class("show-detail"):
                self._mark_open_item()
            return
        if self._detail_from is not None:
            if self._return_to_search:
                self._detail_from = None
                self.search.clear_detail()
                self._show_search()
                results = self.search.query_one("#search-results", OptionList)
                if results.option_count:
                    results.focus()
                else:
                    self.query_one("#search-query", Input).focus()
            else:
                self._show_library(self._detail_from)
            return
        self.app.pop_screen()

    def _section_of(self, widget: Widget | None) -> int | None:
        while widget is not None and widget is not self:
            if widget.id in SECTIONS:
                return SECTIONS.index(widget.id)
            widget = widget.parent if isinstance(widget.parent, Widget) else None
        return None

    def _content_sidebar(self) -> SidebarRows | None:
        if self._section_of(self.focused) != 3:
            return None
        if self._mode == "detail" and self._detail_from is SearchCategory.PLAYLIST:
            return self.library.playlist_rows
        if self._mode == "library" or (
            self._mode == "detail" and self._detail_from is SearchCategory.ALBUM
        ):
            return self.query_one("#browser-sections", SidebarRows)
        return None

    def _highlight_section(self, index: int | None) -> None:
        for rows in self.query(SidebarRows):
            rows.refresh()
        for position, section in enumerate(SECTIONS):
            self.query_one(f"#{section}").set_class(position == index, "active-section")

    def _highlight_focus(self) -> None:
        if (
            self._pending_library_focus is not None
            and self.focused is not self.query_one("#browser-sections")
        ):
            self._pending_library_focus = None
        index = (
            self._section_of(self.focused)
            if self.app.screen_stack[-1:] == [self]
            else None
        )
        waiting_on_header = (
            self.search.pending_detail_focus
            and self.focused is self.query_one("#detail-info")
        )
        if not waiting_on_header:
            self.search.pending_detail_focus = False
        browsing_results = (
            self._mode == "search"
            and bool(self.search.last_query)
            and self.focused is self.search.query_one("#search-results")
            and not self.search.has_class("show-detail")
        )
        if (
            index == 3
            and self._content_target() is None
            and not (waiting_on_header or browsing_results)
        ):
            if self._mode == "detail" and self._detail_from is SearchCategory.PLAYLIST:
                section = 2
            else:
                section = 0 if self._mode == "search" else 1
            self._focus_section(section)
            return
        self._highlight_section(index)

    @on(Search.ContentChanged)
    def _on_content_changed(self) -> None:
        opened = self.search.opened_playlist()
        if opened is not None:
            if self._opened_library_playlist() is not None:
                self.search.show_library_removal_shortcut()
            detail_id, playlist = opened
            self.library.playlist_rows.set_active(
                self.library.playlist_index(playlist.uri)
            )
            if (
                self.app.playlist_client is not None
                and self._owner_detail_id != detail_id
                and not playlist.byline
                and playlist.owner_id
            ):
                self._owner_detail_id = detail_id
                self._load_owner_name(detail_id, playlist.owner_id)
        elif self._mode == "search":
            self._mark_open_item()
        if self._section_of(self.focused) == 3:
            self._highlight_focus()

    @work(exclusive=True, group="playlist-owner")
    async def _load_owner_name(self, detail_id: int, owner_id: str) -> None:
        try:
            name = await self.app.playlist_client.get_playlist_owner_name(owner_id)
        except SpotifyError:
            return
        if name:
            self.search.set_playlist_owner_name(detail_id, name)

    def _content_target(self) -> Widget | None:
        if (
            self.library.display
            and self.library.category is not SearchCategory.PLAYLIST
        ):
            rows = self.library.rows(self.library.category)
        elif self.search.display:
            rows = self.search.focus_target()
        else:
            return None
        if any(not option.disabled for option in rows.options):
            return rows
        if self._detail_header_available() or (
            self._mode == "search" and self.search.has_class("show-detail")
        ):
            return self.query_one("#detail-info")
        return None

    def _focus_section(self, index: int) -> bool:
        target = (
            self.query_one(f"#{SIDEBAR_TARGETS[index]}")
            if index < len(SIDEBAR_TARGETS)
            else self._content_target()
        )
        if target is None:
            return False
        self.set_focus(target, scroll_visible=False)
        return True

    def action_cycle_section(self, direction: int) -> None:
        current = self._section_of(self.focused)
        if current is None:
            current = -1 if direction > 0 else 0
        for step in (1, 2):
            if self._focus_section((current + direction * step) % len(SECTIONS)):
                break

    def on_click(self, event: Click) -> None:
        if self._detail_header_available() and event.widget is not None:
            header = self.query_one("#detail-info")
            if event.widget is header or header in event.widget.ancestors:
                self.action_focus_detail_header()
                return
        section = self._section_of(event.widget)
        if section is not None and section != self._section_of(self.focused):
            self._focus_section(section)

    def _browsing_artist(self) -> bool:
        return self.search.display and self.search.has_class("browse-artist")

    def action_play_playlist(self) -> None:
        self.search.action_play_playlist()

    def _opened_library_playlist(self) -> SearchResult | None:
        opened = self.search.opened_playlist()
        if (
            self.app.playlist_client is not None
            and opened is not None
            and self.library.playlist_index(opened[1].uri) is not None
        ):
            return opened[1]
        return None

    def _playlist_removal_target(self) -> SearchResult | None:
        if self.app.playlist_client is None or isinstance(self.focused, Input):
            return None
        if self.focused is self.library.playlist_rows:
            return self.library.highlighted_playlist()
        if self._section_of(self.focused) == 3:
            return self._opened_library_playlist()
        return None

    def _detail_header_available(self) -> bool:
        album = self.search.opened_album()
        return self._opened_library_playlist() is not None or (
            self.app.likes_client is not None and album is not None and bool(album.uri)
        )

    def action_focus_detail_header(self) -> None:
        self.set_focus(self.query_one("#detail-info"), scroll_visible=False)

    def action_focus_detail_tracks(self) -> None:
        self._focus_section(3)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool:
        if action == "context_menu":
            return self._context_selection() is not None
        if action == "create_playlist":
            return (
                self.focused is self.library.playlist_rows
                and self.app.playlist_client is not None
            )
        if action == "focus_detail_header":
            rows = self.focused
            return (
                self._detail_header_available()
                and isinstance(rows, TrackList)
                and rows.id == "detail-tracks"
                and rows.highlighted is not None
                and all(option.disabled for option in rows.options[: rows.highlighted])
            )
        if action == "focus_detail_tracks":
            return (
                self.focused is self.query_one("#detail-info")
                and isinstance(self._content_target(), TrackList)
                and self._detail_header_available()
            )
        if action == "remove_open_playlist":
            return self._playlist_removal_target() is not None
        if action == "toggle_like":
            return (
                self.app.likes_client is not None
                and self._selected_save_uri() is not None
            )
        if action == "remove_from_playlist":
            return (
                self.app.playlist_client is not None
                and isinstance(self.focused, TrackList)
                and self.focused.id == "detail-tracks"
                and self.search.selected_playlist() is not None
                and self._selected_track() is not None
            )
        if action == "play_playlist":
            return (
                not isinstance(self.focused, Input)
                and self.search.display
                and self.search.check_action(action, parameters)
            )
        if action == "add_to_playlist":
            return not isinstance(self.focused, Input) and (
                self._browsing_artist()
                or (
                    self.app.playlist_client is not None
                    and self._selected_track() is not None
                )
            )
        if action in ("connect", "focus_search"):
            return not isinstance(self.focused, Input)
        if action == "category":
            return self._can_switch_search_category()
        if action in ("toggle_playback", "send_playback"):
            if isinstance(self.focused, Input):
                return False
            if parameters == ("seek",) and self._browsing_artist():
                return True
            return self.playback.send is not None
        return True

    def _selected_track(self) -> str | None:
        rows = self.focused
        if not isinstance(rows, OptionList) or rows.highlighted is None:
            return None
        option = rows.get_option_at_index(rows.highlighted)
        if isinstance(option, TrackOption) and not option.disabled:
            return option.uri
        return None

    def _context_selection(
        self,
    ) -> tuple[OptionList, SearchCategory, SearchResult] | None:
        rows = self.focused
        if not isinstance(rows, OptionList) or rows.highlighted is None:
            return None
        index = rows.highlighted
        if rows.get_option_at_index(index).disabled:
            return None
        if rows is self.library.playlist_rows:
            category, result = (
                SearchCategory.PLAYLIST,
                self.library.highlighted_playlist(),
            )
        elif isinstance(rows, TrackList):
            category, result = SearchCategory.TRACK, rows.tracks[index].result
        elif self.library.display and rows.id == "list-album":
            category, result = SearchCategory.ALBUM, self.library.selected_album()
        else:
            selection = self.search.catalog_selection(rows)
            if selection is None:
                return None
            category, result = selection
        if result is not None and category in (
            SearchCategory.TRACK,
            SearchCategory.ALBUM,
            SearchCategory.PLAYLIST,
        ):
            return rows, category, result
        return None

    def action_context_menu(self) -> None:
        selection = self._context_selection()
        if selection is None:
            return
        self._cancel_query()
        self._prepare_context_menu(*selection)

    @work(exclusive=True, group="context-menu")
    async def _prepare_context_menu(
        self, rows: OptionList, category: SearchCategory, item: SearchResult
    ) -> None:
        # Capture identity and any playback/removal context before a permission check awaits.
        index = rows.highlighted
        if index is None or self._context_selection() != (rows, category, item):
            return
        option = rows.get_option_at_index(index)
        uri = item.uri
        actions: dict[str, Callable[[], None]] = {}
        playlist_client = self.app.playlist_client
        likes_client = self.app.likes_client

        if category is SearchCategory.TRACK and uri:
            playback_client = likes_client or playlist_client
            if self.playback.send is not None and (
                playback_client is None or playback_client.auth.has_scopes(MODIFY_SCOPE)
            ):
                target: PlayTarget | None = uri
                if isinstance(rows, TrackList) and rows.id == "detail-tracks":
                    target = self.search.track_context(rows.tracks[index])
                elif rows.id == "list-track":
                    target = self.library.play_target(category, index)
                if target is not None:
                    actions["Play"] = partial(self._context_play, target)
            if playlist_client and playlist_client.auth.has_scopes(
                *PLAYLIST_EDIT_SCOPES, PLAYLIST_SCOPE, COLLABORATIVE_SCOPE
            ):
                actions["Add to playlist"] = partial(
                    self._open_playlist_picker, uri, rows
                )
        elif category in (SearchCategory.ALBUM, SearchCategory.PLAYLIST):
            label = (
                "Open album" if category is SearchCategory.ALBUM else "Open playlist"
            )
            if rows is self.library.playlist_rows or rows.id == "list-album":
                actions[label] = partial(
                    self.on_open_library_detail,
                    OpenLibraryDetail(category, item, index),
                )
            else:
                actions[label] = partial(
                    self.search.open_catalog_item,
                    category,
                    item,
                    from_artist=rows.id == "artist-releases",
                )

        if (
            uri
            and category in (SearchCategory.TRACK, SearchCategory.ALBUM)
            and likes_client
            and likes_client.auth.has_scopes(LIBRARY_SCOPE, LIBRARY_MODIFY_SCOPE)
        ):
            label = (
                "Like / Unlike"
                if category is SearchCategory.TRACK
                else "Save / Unsave album"
            )
            actions[label] = partial(self._queue_like, uri, rows.id == "list-track")

        if (
            playlist_client
            and uri
            and category is SearchCategory.PLAYLIST
            and (
                self.library.playlist_index(uri) is not None
                and playlist_client.auth.has_scopes(PLAYLIST_PUBLIC_EDIT_SCOPE)
            )
        ):
            actions["Remove playlist from library"] = partial(
                self._confirm_playlist_removal, item, rows
            )

        if (
            playlist_client
            and uri
            and isinstance(rows, TrackList)
            and rows.id == "detail-tracks"
            and (playlist := self.search.selected_playlist()) is not None
            and playlist[1].uri
            and playlist_client.auth.has_scopes(*PLAYLIST_EDIT_SCOPES, PLAYLIST_SCOPE)
        ):
            detail_id, result = playlist
            track = rows.tracks[index]
            try:
                snapshot = await playlist_client.playlist_removal_snapshot(result.uri)
            except SpotifyError:
                pass
            else:
                actions["Remove from playlist"] = partial(
                    self._confirm_track_removal,
                    rows,
                    detail_id,
                    result,
                    track,
                    snapshot,
                )

        if (
            self.app.screen_stack[-1:] != [self]
            or self._context_selection() != (rows, category, item)
            or rows.highlighted != index
        ):
            return
        if not actions:
            self.notify("No actions available for this item.", severity="warning")
            return

        def finish(action: str | None) -> None:
            if rows.is_mounted:
                if option in rows.options:
                    rows.highlighted = rows.options.index(option)
                self.set_focus(rows, scroll_visible=False)
            if action is not None:
                actions[action]()

        self.app.push_screen(ContextMenu(item.name, tuple(actions)), finish)

    @work
    async def _context_play(self, target: PlayTarget) -> None:
        if not await self.playback.play_track(target) and self.playback.message:
            self.notify(self.playback.message, severity="warning", markup=False)
        self.sync_playback()

    def _selected_save_uri(self) -> str | None:
        if (uri := self._selected_track()) is not None:
            return uri if uri.startswith("spotify:track:") else None
        focused = self.focused
        if focused is self.query_one("#detail-info"):
            album = self.search.opened_album()
        elif isinstance(focused, OptionList) and focused.highlighted is not None:
            if focused.get_option_at_index(focused.highlighted).disabled:
                return None
            if self.library.display and focused.id == "list-album":
                album = self.library.selected_album()
            else:
                album = self.search.selected_album(focused)
        else:
            return None
        if album is not None and album.uri and album.uri.startswith("spotify:album:"):
            return album.uri
        return None

    def action_toggle_like(self) -> None:
        uri = self._selected_save_uri()
        if uri is not None:
            self._queue_like(uri, self.focused.id == "list-track")

    def _queue_like(self, uri: str, from_liked_songs: bool) -> None:
        if self.app.likes_client is None or uri in self._like_pending:
            return
        now = monotonic()
        if (
            self._last_like is not None
            and self._last_like[0] == uri
            and now < self._last_like[1]
        ):
            return
        self._like_pending.add(uri)
        self._toggle_like(uri, from_liked_songs)

    @work
    async def _toggle_like(self, uri: str, from_liked_songs: bool) -> None:
        category = (
            SearchCategory.ALBUM
            if uri.startswith("spotify:album:")
            else SearchCategory.TRACK
        )
        try:
            async with self._saved_lock:
                if uri in self._saved_uncertain or (
                    uri not in self._saved and not from_liked_songs
                ):
                    self._saved.update(
                        await self.app.likes_client.check_saved_items([uri])
                    )
                    self._saved_uncertain.discard(uri)
                saved = not self._saved.get(uri, from_liked_songs)
                await self.app.likes_client.set_item_saved(uri, saved)
                self._saved[uri] = saved
                self.library.saved_item_changed(category, uri, saved)
                self._highlight_focus()
                if category is SearchCategory.ALBUM:
                    message = (
                        "Album saved to Library"
                        if saved
                        else "Album removed from Library"
                    )
                else:
                    message = (
                        "Saved to Liked Songs."
                        if saved
                        else "Removed from Liked Songs."
                    )
                self.notify(message, timeout=2)
        except SpotifyError as error:
            if isinstance(error, LibraryWriteUncertain):
                self._saved_uncertain.add(uri)
            message = str(error)
            if isinstance(error, SignInRequired):
                self.playback.needs_sign_in = True
                message += " Return to Now Playing and press r to authorize."
            self.notify(message, severity="warning", timeout=3, markup=False)
        finally:
            self._like_pending.discard(uri)
            self._last_like = (uri, monotonic() + 0.25)

    def action_add_to_playlist(self) -> None:
        if self._browsing_artist():
            self.search.action_release_group("album")
            return
        uri = self._selected_track()
        if uri is not None:
            self._open_playlist_picker(uri, self.focused)

    def _open_playlist_picker(self, uri: str, rows: Widget | None) -> None:
        client = self.app.playlist_client
        if client is None:
            return
        self._cancel_query()

        def restore_focus(playlist_uri: str | None) -> None:
            if rows is not None and rows.is_mounted:
                rows.focus()
            if playlist_uri is not None:
                self.search.refresh_open_playlist(playlist_uri)

        self.app.push_screen(PlaylistPicker(client, uri), restore_focus)

    def action_create_playlist(self) -> None:
        client = self.app.playlist_client
        if client is None or self.focused is not self.library.playlist_rows:
            return

        def finish(playlist: SearchResult | None) -> None:
            self.library.playlist_rows.focus(scroll_visible=False)
            if playlist is not None:
                self.notify(
                    f"Created playlist: {playlist.name}", timeout=2, markup=False
                )
                self.library.refresh_playlists(playlist)

        self.app.push_screen(CreatePlaylist(client), finish)

    def action_remove_from_playlist(self) -> None:
        if self._preparing_removal:
            return
        self._preparing_removal = True
        self._prepare_removal()

    def action_remove_open_playlist(self) -> None:
        playlist = self._playlist_removal_target()
        if playlist is not None:
            self._confirm_playlist_removal(playlist, self.focused)

    def _confirm_playlist_removal(
        self, playlist: SearchResult, origin: Widget | None
    ) -> None:
        client = self.app.playlist_client
        if client is None or playlist.uri is None:
            return
        uri = playlist.uri

        def finish(removed: bool | None) -> None:
            restore = origin
            if removed:
                opened = self.search.opened_playlist()
                if opened is not None and opened[1].uri == uri:
                    self.action_back()
                    restore = self.library.playlist_rows
                self.library.remove_playlist(uri)
                self.notify(
                    f"Removed {playlist.name} from your library.",
                    timeout=2,
                    markup=False,
                )
            if restore is not None and restore.is_mounted:
                restore.focus(scroll_visible=False)

        self.app.push_screen(RemovePlaylist(client, uri, playlist.name), finish)

    @work
    async def _prepare_removal(self) -> None:
        try:
            client = self.app.playlist_client
            playlist = self.search.selected_playlist()
            rows = self.focused
            if client is None or playlist is None or not isinstance(rows, TrackList):
                return
            detail_id, result = playlist
            index = rows.highlighted
            if index is None or not result.uri or not self._selected_track():
                return
            track = rows.tracks[index]
            snapshot = await client.playlist_removal_snapshot(result.uri)
            current = self.search.selected_playlist()
            if (
                self.app.screen_stack[-1:] != [self]
                or self.focused is not rows
                or rows.highlighted != index
                or current is None
                or current[0] != detail_id
            ):
                return

            self._confirm_track_removal(rows, detail_id, result, track, snapshot)
        except SpotifyError as error:
            message = str(error)
            if isinstance(error, SignInRequired):
                self.playback.needs_sign_in = True
                message += " Return to Now Playing and press r to authorize."
            if self.app.screen_stack[-1:] == [self]:
                self.notify(message, severity="warning", markup=False)
        finally:
            self._preparing_removal = False

    def _confirm_track_removal(
        self,
        rows: TrackList,
        detail_id: int,
        playlist: SearchResult,
        track: ContextTrack,
        snapshot: str,
    ) -> None:
        client = self.app.playlist_client
        if client is None or playlist.uri is None:
            return

        def finish(total: int | None) -> None:
            if total is not None:
                if track in rows.tracks:
                    self.search.playlist_track_removed(
                        detail_id, rows.tracks.index(track), total
                    )
                self.notify(f"Track removed from {playlist.name}.", markup=False)
            if rows.is_mounted and self._content_target() is rows:
                rows.focus()
            else:
                self._focus_section(2)

        self.app.push_screen(
            RemoveTrack(client, playlist.uri, playlist.name, track, snapshot), finish
        )

    def action_toggle_playback(self) -> None:
        self.action_send_playback(PlaybackCommand.TOGGLE)

    def action_send_playback(self, command: str) -> None:
        if command == "seek" and self._browsing_artist():
            self.search.action_release_group("single")
            return
        self._run_command(PlaybackCommand(command))

    @work
    async def _run_command(self, command: PlaybackCommand) -> None:
        accepted = await self.playback.command(command)
        if (
            not accepted
            and self.playback.message
            and self.app.screen_stack[-1:] == [self]
        ):
            self.notify(self.playback.message, severity="warning")
        self.sync_playback()

    @work
    async def action_connect(self) -> None:
        await self.playback.refresh(interactive=True)
        self.sync_playback()
        if not self.playback.needs_sign_in:
            if self.focused is self.library.playlist_rows:
                self.library.retry_page(SearchCategory.PLAYLIST)
            elif self._mode == "library":
                self.library.retry_page(self.library.category)
            elif self.search.display:
                self.search.retry_detail_page()

    def _show_equalizer(self, live: bool) -> bool:
        frame = self._equalizer.frame if live else PAUSED_EQUALIZER
        visible = False
        for rows in self.query(PlayingRows):
            visible = rows.show_equalizer(frame, live) or visible
        return visible

    def _animate_equalizer(self) -> None:
        if self._equalizer_timer is None:
            return
        if self.app.screen_stack[-1:] != [self] or not self.playback.is_playing:
            self._equalizer_timer.pause()
            return
        self._equalizer.step()
        if not self._show_equalizer(True):
            self._equalizer_timer.pause()

    def sync_playback(self) -> None:
        if self.app.screen_stack[-1:] != [self]:
            return
        self.query_one(MiniPlayer).sync()
        track = self.playback.track
        uri = track.uri if track else None
        if uri != self._playing_uri:
            self._playing_uri = uri
            for rows in self.query(PlayingRows):
                rows.show_playing(uri)
        # Animate only while playing and the playing row is on screen.
        live = bool(uri) and self.playback.is_playing
        visible = self._show_equalizer(live)
        if self._equalizer_timer is not None:
            if live and visible:
                self._equalizer_timer.resume()
            else:
                self._equalizer_timer.pause()
        duration = track.duration if track else 0
        position = progress_sample(self.playback.position, duration)
        previous = self._progress
        if (position, duration) != previous:
            self._progress = (position, duration)
            self.query_one("#browser-progress", ProgressBar).update(
                total=duration or 1, progress=position
            )
        seconds = (int(position), int(duration))
        if previous is None or seconds != (int(previous[0]), int(previous[1])):
            self.query_one("#browser-time", Static).update(
                f"{format_time(seconds[0])} / {format_time(seconds[1])}"
                if track
                else ""
            )
