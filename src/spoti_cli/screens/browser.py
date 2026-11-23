from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.events import Key, Resize
from textual.screen import Screen
from textual.timer import Timer
from textual.widgets import Input, OptionList, ProgressBar, Static
from textual.widgets.option_list import Option

from ..playback import LivePlayback, PlaybackCommand
from ..spotify.errors import SignInRequired, SpotifyError
from ..spotify.search import SearchCategory
from .library import Library, OpenLibraryDetail, SavedItems, SidebarRows
from .mini_player import MiniPlayer, format_time
from .now_playing import PLAYBACK_BINDINGS
from .playlist_picker import PlaylistPicker
from .remove_track import RemoveTrack
from .search import CATEGORIES, ArtistReleases, CatalogSearch, ContextTracks, Search
from .track_list import PlayingRows, TrackList, TrackOption


class Browser(Screen[None]):
    BINDINGS = [
        *PLAYBACK_BINDINGS,
        Binding("ctrl+g", "app.pop_screen", "Now Playing", priority=True),
        Binding("escape", "back", "Back"),
        Binding("f6", "focus_pane", "Switch pane"),
        Binding("slash", "focus_search", "Search"),
        Binding("L", "library", "Library"),
        Binding("r", "connect", "Connect/Retry"),
        Binding("m", "more", "More / Retry"),
        Binding("a", "add_to_playlist", "Add to playlist"),
        Binding("d", "remove_from_playlist", "Remove from playlist"),
        *(
            Binding(
                str(index), f"category({index - 1})", f"Category {index}", priority=True
            )
            for index in range(1, 5)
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
        self._mode = "search"
        self._detail_from: SearchCategory | None = None
        self._return_to_search = False
        self._sidebar_focus = "search-query"
        self._query_timer: Timer | None = None
        self._progress: tuple[int, int] | None = None
        self._playing_uri: str | None = None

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
            with Vertical(id="browser-content"):
                yield self.search
                yield self.library
        with Vertical(id="browser-footer"):
            yield MiniPlayer(self.playback)
            with Horizontal(id="browser-time-row"):
                yield ProgressBar(
                    total=1,
                    show_percentage=False,
                    show_eta=False,
                    id="browser-progress",
                )
                yield Static("— / —", id="browser-time")
            yield Static(
                "[Ctrl+G] Now Playing  [Tab] Focus  [F6] Pane  [a] Add  [m] More  [Esc] Back",
                id="browser-keys",
                markup=False,
            )

    def on_mount(self) -> None:
        self.library.display = False
        self.query_one("#search-query", Input).focus()
        self._sync_player()
        self.set_interval(0.25, self._sync_player)
        self.set_interval(5, self._poll_playback)
        if self.library.saved_items is not None:
            self.library.action_more(SearchCategory.PLAYLIST)

    def on_resize(self, event: Resize) -> None:
        self.set_class(event.size.width < 48, "narrow")

    def open(self) -> None:
        self._sync_player()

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
        self._set_sidebar_active()

    def _set_sidebar_active(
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

    def _submit(self, value: str, *, focus_results: bool) -> None:
        self._query_timer = None
        self._detail_from = None
        self._show_search()
        self.search.submit(value, focus_results=focus_results)

    def on_input_changed(self, event: Input.Changed) -> None:
        self._cancel_query()
        self.search.invalidate()
        self._query_timer = self.set_timer(
            0.35, lambda: self._submit(event.value, focus_results=False)
        )

    def on_input_submitted(self, event: Input.Submitted) -> None:
        pending = self._cancel_query()
        rows = self.search.query_one("#search-results", OptionList)
        if (
            not pending
            and self._mode == "search"
            and self.search.last_query == event.value.strip()
            and not self.search.has_class("show-detail")
            and rows.option_count
        ):
            rows.focus()
        else:
            self._submit(event.value, focus_results=True)

    def on_key(self, event: Key) -> None:
        if event.key == "down" and isinstance(self.focused, Input):
            rows = self.search.query_one("#search-results", OptionList)
            if (
                self._mode == "search"
                and not self.search.has_class("show-detail")
                and rows.option_count
            ):
                rows.focus()
            else:
                self.query_one("#browser-sections", OptionList).focus()
            event.stop()

    def on_option_list_option_highlighted(
        self, event: OptionList.OptionHighlighted
    ) -> None:
        if event.option_list.id in ("browser-sections", "list-playlist"):
            self.library.mark(event.option_list)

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
        self._set_sidebar_active(
            event.category,
            event.index if event.category is SearchCategory.PLAYLIST else None,
        )

    def _show_library(self, category: SearchCategory) -> None:
        self._cancel_query()
        self.search.clear_detail()
        self._detail_from = None
        self._mode = "library"
        self.search.display = False
        self.library.display = True
        self.library.activate(category)
        self._set_sidebar_active(category)

    def action_focus_search(self) -> None:
        if self._mode != "search":
            self.search.clear_detail()
            self._detail_from = None
            self._show_search()
        self.query_one("#search-query", Input).focus()

    def action_library(self) -> None:
        self._show_library(self.library.category)

    def action_category(self, index: int) -> None:
        if self._mode == "search":
            self._cancel_query()
            self.search.action_category(CATEGORIES[index].value)
        elif self._mode == "library" and index == 3:
            self._show_library(SearchCategory.RECENT)
        elif self._mode == "library":
            self._show_library(
                (SearchCategory.TRACK, SearchCategory.ALBUM, SearchCategory.PLAYLIST)[
                    index
                ]
            )

    def action_more(self) -> None:
        if self.focused is self.library.playlist_rows:
            self.library.action_more(SearchCategory.PLAYLIST)
        elif self._mode == "library":
            self.library.more_or_retry()
        elif self.search.has_class("show-detail"):
            self.search.more_or_retry()

    def action_back(self) -> None:
        if self._cancel_query():
            self.search.invalidate()
        if self.search.display and self.search.back():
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

    def action_focus_pane(self) -> None:
        sidebar = self.query_one("#browser-sidebar", Vertical)
        if self.focused in sidebar.walk_children():
            self._sidebar_focus = self.focused.id or "search-query"
            if (
                self._mode == "library"
                and self.library.category is not SearchCategory.PLAYLIST
            ):
                self.library.rows(self.library.category).focus()
                return
            for identifier in (
                "artist-releases",
                "detail-tracks",
                "detail-info",
                "search-results",
            ):
                widget = self.search.query_one(f"#{identifier}")
                if (
                    self.search.display
                    and widget.visible
                    and widget.region.height
                    and widget.can_focus
                ):
                    widget.focus()
                    return
            self.query_one("#browser-content", Vertical).focus()
        else:
            sidebar.query_one(f"#{self._sidebar_focus}").focus()

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool:
        if action == "remove_from_playlist":
            return (
                self.app.playlist_client is not None
                and isinstance(self.focused, TrackList)
                and self.focused.id == "detail-tracks"
                and self.search.selected_playlist() is not None
                and self._selected_track() is not None
            )
        if action == "add_to_playlist":
            return (
                self.app.playlist_client is not None
                and self._selected_track() is not None
            )
        if action == "connect":
            return not isinstance(self.focused, Input)
        if action == "category":
            return not isinstance(self.focused, Input)
        if action in ("toggle_playback", "send_playback"):
            if isinstance(self.focused, Input):
                return False
            if (
                parameters == ("seek",)
                and self.search.display
                and self.search.has_class("browse-artist")
            ):
                return False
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

    def action_add_to_playlist(self) -> None:
        client = self.app.playlist_client
        uri = self._selected_track()
        if client is None or uri is None:
            return
        rows = self.focused
        self._cancel_query()

        def restore_focus(playlist_uri: str | None) -> None:
            if rows is not None and rows.is_mounted:
                rows.focus()
            if playlist_uri is not None:
                self.search.refresh_open_playlist(playlist_uri)

        self.app.push_screen(PlaylistPicker(client, uri), restore_focus)

    def action_remove_from_playlist(self) -> None:
        if self._preparing_removal:
            return
        self._preparing_removal = True
        self._prepare_removal()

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
            if (
                self.app.screen_stack[-1:] != [self]
                or self.focused is not rows
                or rows.highlighted != index
                or self.search.selected_playlist() != playlist
            ):
                return

            def finish(total: int | None) -> None:
                if total is not None:
                    self.search.playlist_track_removed(detail_id, index, total)
                    self.notify(f"Track removed from {result.name}.", markup=False)
                if rows.is_mounted:
                    rows.focus()

            self.app.push_screen(
                RemoveTrack(client, result.uri, result.name, track, snapshot), finish
            )
        except SpotifyError as error:
            message = str(error)
            if isinstance(error, SignInRequired):
                self.playback.needs_sign_in = True
                message += " Return to Now Playing and press r to authorize."
            if self.app.screen_stack[-1:] == [self]:
                self.notify(message, severity="warning", markup=False)
        finally:
            self._preparing_removal = False

    def action_toggle_playback(self) -> None:
        self.action_send_playback(PlaybackCommand.TOGGLE)

    def action_send_playback(self, command: str) -> None:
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
        self._sync_player()

    @work
    async def action_connect(self) -> None:
        await self.playback.refresh(interactive=True)
        self._sync_player()

    @work
    async def _poll_playback(self) -> None:
        if self.app.screen_stack[-1:] == [self]:
            await self.playback.refresh()
            self._sync_player()

    def _sync_player(self) -> None:
        if self.app.screen_stack[-1:] != [self]:
            return
        self.query_one(MiniPlayer).sync()
        position = int(self.playback.position)
        track = self.playback.track
        uri = track.uri if track else None
        if uri != self._playing_uri:
            self._playing_uri = uri
            for rows in self.query(PlayingRows):
                rows.show_playing(uri)
        duration = int(track.duration) if track else 0
        if (position, duration) != self._progress:
            self._progress = (position, duration)
            self.query_one("#browser-progress", ProgressBar).update(
                total=max(1, duration), progress=position
            )
            self.query_one("#browser-time", Static).update(
                f"{format_time(position)} / {format_time(duration)}"
                if track
                else "— / —"
            )
