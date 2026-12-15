from collections.abc import Awaitable, Callable
from dataclasses import replace

from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.containers import Vertical, VerticalScroll
from textual.content import Content
from textual.message import Message
from textual.widgets import Input, OptionList, Static, Tab, Tabs
from textual.widgets.option_list import Option
from textual.worker import Worker

from ..playback import ContextPlayback, LivePlayback
from ..spotify.errors import SignInRequired, SpotifyError
from ..spotify.search import (
    ContextTrack,
    ReleaseGroup,
    ReleasePage,
    SearchCategory,
    SearchResult,
    TrackPage,
)
from ..widgets.loading import LoadingStatus
from .mini_player import MiniPlayer
from .track_list import (
    PagedOptionList,
    PlayingRows,
    TrackHeaders,
    TrackList,
    TrackOption,
)

CatalogSearch = Callable[[str, SearchCategory], Awaitable[list[SearchResult]]]
ContextTracks = Callable[[str, int], Awaitable[TrackPage]]
ArtistReleases = Callable[[str, ReleaseGroup, int], Awaitable[ReleasePage]]
CATEGORIES = (
    SearchCategory.TRACK,
    SearchCategory.ARTIST,
    SearchCategory.ALBUM,
    SearchCategory.PLAYLIST,
)


class Search(Vertical):
    class ContentChanged(Message):
        pass

    def __init__(
        self,
        playback: LivePlayback,
        search_catalog: CatalogSearch | None,
        context_tracks: ContextTracks | None = None,
        artist_releases: ArtistReleases | None = None,
    ) -> None:
        super().__init__(id="browser-search")
        self.playback = playback
        self.search_catalog = search_catalog
        self.context_tracks = context_tracks
        self.artist_releases = artist_releases
        self.external_detail = False
        self.category = SearchCategory.TRACK
        self._results: list[SearchResult] = []
        self._result_positions: dict[SearchCategory, tuple[SearchResult, float]] = {}
        self._search_id = 0
        self._search_worker: Worker[None] | None = None
        self.last_query = ""
        self._playing = False
        self._detail_id = 0
        self._context_uri: str | None = None
        self._next_offset: int | None = None
        self._loading_tracks = False
        self.pending_detail_focus = False
        self._track_page_failed = False
        self._detail_result: SearchResult | None = None
        self._detail_category: SearchCategory | None = None
        self._detail_total: int | None = None
        self._artist: SearchResult | None = None
        self._release_group = ReleaseGroup.ALBUM
        self._releases: list[SearchResult] = []
        self._release_uris: set[str] = set()
        self._release_offset: int | None = None
        self._loading_releases = False
        self._release_page_failed = False

    def compose(self) -> ComposeResult:
        with Vertical(id="search-panel"):
            yield Tabs(
                *(
                    Tab(f"{index} {category.label}", id=category.value)
                    for index, category in enumerate(CATEGORIES, 1)
                ),
                id="search-tabs",
            )
            yield LoadingStatus(
                "Enter a track name to search.", id="search-status", markup=False
            )
            yield TrackHeaders(id="search-track-columns")
            yield PlayingRows(id="search-results")
            yield Static(
                "[Tab] Focus  [1–4] Category  [↑/↓] Select  [Enter] Open  [Esc] Back",
                id="search-shortcuts",
                markup=False,
            )
            with Vertical(id="search-detail"):
                with VerticalScroll(id="detail-info"):
                    yield Static(id="detail-metadata", markup=False)
                yield LoadingStatus(id="detail-status", markup=False)
                yield TrackHeaders(id="track-columns")
                yield TrackList()
                yield Static(id="release-groups")
                yield LoadingStatus(id="release-status", markup=False)
                yield PagedOptionList(id="artist-releases")
                yield Static(
                    "[Esc] Back to Search", id="detail-shortcuts", markup=False
                )

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool:
        if action == "play_playlist":
            return self.has_class("browse-tracks") and bool(
                self._context_uri and self._context_uri.startswith("spotify:playlist:")
            )
        return True

    def action_category(self, category: str) -> None:
        self._switch_category(SearchCategory(category))

    def on_tabs_tab_activated(self, event: Tabs.TabActivated) -> None:
        if (
            event.tab.id is not None
            and event.tab.id == self.query_one(Tabs).active
            and event.tab.id != self.category.value
        ):
            self._switch_category(SearchCategory(event.tab.id))

    def _switch_category(self, category: SearchCategory) -> None:
        tabs = self.query_one(Tabs)
        if not self.display or self.external_detail:
            tabs.active = self.category.value
            return
        rows = self.query_one("#search-results", OptionList)
        nested = self.has_class("show-detail")
        focused = self.screen.focused
        focus_results = focused is not None and self in focused.ancestors
        if category is self.category:
            if nested:
                self.clear_detail()
                self.post_message(self.ContentChanged())
                if focus_results:
                    self._restore_parent_focus(rows)
            return
        if rows.highlighted is not None:
            self._result_positions[self.category] = (
                self._results[rows.highlighted],
                rows.scroll_y,
            )
        self.category = category
        tabs.active = category.value
        field = self.screen.query_one("#search-query", Input)
        field.placeholder = f"{category.title()} name"
        self.submit(field.value)
        if focus_results:
            self.screen.set_focus(rows, scroll_visible=False)

    def back(self) -> bool:
        if self.has_class("browse-tracks") and self._artist is not None:
            self._detail_id += 1
            self.pending_detail_focus = False
            self._loading_tracks = False
            self.workers.cancel_group(self, "context-tracks")
            self.remove_class("browse-tracks")
            self._show_artist(self._artist)
            self._restore_parent_focus(self.focus_target())
        elif self.has_class("show-detail") and not self.external_detail:
            self._close_detail()
            self._restore_parent_focus(self.query_one("#search-results", OptionList))
        else:
            return False
        return True

    def _restore_parent_focus(self, rows: OptionList) -> None:
        target = rows
        if not rows.option_count:
            target = self.query_one(
                "#detail-info" if self.has_class("show-detail") else "#search-query"
            )
        self.screen.set_focus(target, scroll_visible=False)

    def _close_detail(self) -> None:
        self.remove_class("show-detail", "browse-tracks", "browse-artist")
        self._detail_id += 1
        self.pending_detail_focus = False
        self._loading_tracks = False
        self._loading_releases = False
        self._artist = None
        self.workers.cancel_group(self, "context-tracks")
        self.workers.cancel_group(self, "artist-releases")
        self.query_one("#detail-status", LoadingStatus).stop_loading()
        self.query_one("#release-status", LoadingStatus).stop_loading()

    def open_detail(self, category: SearchCategory, result: SearchResult) -> None:
        self.clear_detail()
        self.external_detail = True
        self.add_class("detail-only")
        self._show_detail(result, category)

    def clear_detail(self) -> None:
        self.external_detail = False
        self.remove_class("detail-only")
        self._close_detail()

    @property
    def results_loading(self) -> bool:
        return self._search_worker is not None and not self._search_worker.is_finished

    @on(Worker.StateChanged)
    def _on_search_worker_state(self, event: Worker.StateChanged) -> None:
        if event.worker is self._search_worker and event.worker.is_finished:
            self.post_message(self.ContentChanged())

    def invalidate(self) -> None:
        self._search_id += 1
        self._search_worker = None
        self.workers.cancel_group(self, "search")
        self.query_one("#search-status", LoadingStatus).stop_loading()

    def submit(self, query: str) -> None:
        self.clear_detail()
        query = query.strip()
        if query != self.last_query:
            self._result_positions.clear()
        self.last_query = query
        self._search_id += 1
        self._results = []
        self.query_one("#search-results", OptionList).clear_options()
        self.remove_class("show-search-track-columns")
        self._search_worker = self._search(
            self.last_query, self.category, self._search_id
        )
        self.post_message(self.ContentChanged())

    @work(exclusive=True, group="search")
    async def _search(
        self, query: str, category: SearchCategory, search_id: int
    ) -> None:
        if search_id != self._search_id:
            return
        status = self.query_one("#search-status", LoadingStatus)
        if not query:
            status.update(f"Enter a {category} name to search.")
            return
        if self.search_catalog is None:
            status.update(
                "Spotify search is unavailable. Check your Spotify configuration."
            )
            return
        try:
            with status.loading("Searching Spotify…"):
                matches = await self.search_catalog(query, category)
        except SpotifyError as error:
            if search_id == self._search_id:
                message = str(error)
                if isinstance(error, SignInRequired):
                    self.playback.needs_sign_in = True
                    message += " Press Ctrl+G, then r to sign in."
                status.update(message)
            return
        if search_id != self._search_id:
            return

        self._results = matches
        results = self.query_one("#search-results", OptionList)
        results.add_options(
            TrackOption(result, result.duration_ms)
            if category is SearchCategory.TRACK
            else Option(self._result_prompt(result))
            for result in matches
        )
        if matches:
            self.set_class(
                category is SearchCategory.TRACK, "show-search-track-columns"
            )
            status.update("")
            results.highlighted = 0
            if position := self._result_positions.get(category):
                previous, scroll = position
                selected = next(
                    (
                        index
                        for index, item in enumerate(matches)
                        if (
                            item.uri == previous.uri
                            if previous.uri
                            else item == previous
                        )
                    ),
                    None,
                )
                if selected is not None:
                    results.highlighted = selected

                    def restore_scroll() -> None:
                        if (
                            search_id == self._search_id
                            and results.highlighted == selected
                        ):
                            results.scroll_to(y=scroll, animate=False, immediate=True)

                    self.call_after_refresh(restore_scroll)
        else:
            status.update(f"No {category.label.lower()} found.")

    @staticmethod
    def _result_prompt(result: SearchResult) -> Text:
        suffix = f" · {result.byline}" if result.byline else ""
        return Text(f"  {result.name}{suffix}")

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option_list.id == "artist-releases":
            if event.option_index < len(self._releases):
                self.open_catalog_item(
                    SearchCategory.ALBUM,
                    self._releases[event.option_index],
                    from_artist=True,
                )
            return
        if event.option_list.id == "detail-tracks":
            tracks = self.query_one(TrackList).tracks
            if event.option_index < len(tracks) and self._context_uri:
                track = tracks[event.option_index]
                if track.result.uri and not self._playing:
                    self._start_context(self.track_context(track))
            return
        if event.option_index >= len(self._results):
            return
        result = self._results[event.option_index]
        if self.category is not SearchCategory.TRACK:
            self.open_catalog_item(self.category, result)
        elif not self._playing and result.uri:
            self._playing = True
            self.query_one("#search-status", LoadingStatus).update("Starting playback…")
            self.app.run_worker(self._play_track(result.uri, self._search_id))

    def open_catalog_item(
        self,
        category: SearchCategory,
        result: SearchResult,
        *,
        from_artist: bool = False,
    ) -> None:
        if from_artist:
            self.remove_class("browse-artist")
            if self._loading_releases:
                status = self.query_one("#release-status", LoadingStatus)
                status.stop_loading()
                status.update("")
            self._loading_releases = False
            self.workers.cancel_group(self, "artist-releases")
        self._show_detail(result, category)

    def catalog_selection(
        self, rows: OptionList
    ) -> tuple[SearchCategory, SearchResult] | None:
        index = rows.highlighted
        if index is None or not self.display:
            return None
        if rows.id == "artist-releases" and self.has_class("browse-artist"):
            category, items = SearchCategory.ALBUM, self._releases
        elif rows.id == "search-results" and not self.has_class("show-detail"):
            category, items = self.category, self._results
        else:
            return None
        return (category, items[index]) if index < len(items) else None

    def track_context(self, track: ContextTrack) -> ContextPlayback | None:
        uri = track.result.uri
        if self._context_uri and uri:
            return ContextPlayback(self._context_uri, track.position, uri)
        return None

    def _show_detail(
        self, result: SearchResult, category: SearchCategory | None = None
    ) -> None:
        category = category or self.category
        if category is SearchCategory.ARTIST:
            self._artist = result
            self._show_artist(result)
            self._begin_detail_focus()
            self._reset_releases(ReleaseGroup.ALBUM)
            return
        self._detail_total = None
        self._show_metadata(result, category)
        self.add_class("browse-tracks")
        self._detail_id += 1
        self._context_uri = result.uri
        self._detail_result = result
        self._detail_category = category
        self._next_offset = 0
        self._track_page_failed = False
        self.query_one(TrackList).reset()
        shortcuts = "[↑/↓] Select  [Enter] Play  [Esc] Back"
        if category is SearchCategory.ALBUM and result.uri:
            shortcuts += (
                "\n[↑ at first song] Album header  [f] Save / Unsave focused item"
            )
        if category is SearchCategory.PLAYLIST and result.uri:
            shortcuts += "\n[P] Play playlist  [d] Remove song (editable playlists)"
        self.query_one("#detail-shortcuts", Static).update(shortcuts)
        self._begin_detail_focus()
        if self.context_tracks is None or result.uri is None:
            self.query_one("#detail-status", LoadingStatus).update(
                "Track list unavailable."
            )
            self._finish_detail_focus()
        else:
            self._request_tracks()
        self.post_message(self.ContentChanged())

    def focus_target(self) -> OptionList:
        if self.has_class("browse-artist"):
            return self.query_one("#artist-releases", OptionList)
        if self.has_class("browse-tracks"):
            return self.query_one(TrackList)
        return self.query_one("#search-results", OptionList)

    def _show_metadata(self, result: SearchResult, category: SearchCategory) -> None:
        if category in (SearchCategory.ALBUM, SearchCategory.PLAYLIST):
            self._update_track_header(result, category)
        else:
            metadata = [
                Content.assemble((f"{label}: ", "$text-muted"), value)
                for label, value in result.metadata
            ] or [Content.styled("No additional metadata available.", "$text-muted")]
            self.query_one("#detail-metadata", Static).update(
                Content("\n").join(
                    [
                        Content.styled(result.name, "bold"),
                        Content.styled(category.title(), "$text-muted"),
                        *metadata,
                    ]
                )
            )
        self.add_class("show-detail")
        detail = self.query_one("#detail-info", VerticalScroll)
        detail.scroll_home(animate=False)

    def _update_track_header(
        self, result: SearchResult, category: SearchCategory, total: int | None = None
    ) -> None:
        if total is not None:
            self._detail_total = total
        metadata = dict(result.metadata)
        owner_key = "Artist" if category is SearchCategory.ALBUM else "Owner"
        byline = metadata.get(owner_key) or result.byline
        parts = [category.title()]
        if byline:
            parts.append(byline)
        year = metadata.get("Released", "")[:4]
        if category is SearchCategory.ALBUM and len(year) == 4 and year.isdigit():
            parts.append(year)
        count = str(total) if total is not None else metadata.get("Track count")
        if count is not None:
            parts.append(f"{count} track" if count == "1" else f"{count} tracks")
        lines = [
            Content.styled(" ".join(result.name.split()), "bold"),
            Content.styled(" · ".join(parts), "$text-muted"),
        ]
        if description := metadata.get("Description"):
            lines.append(Content.styled(" ".join(description.split()), "$text-muted"))
        self.query_one("#detail-metadata", Static).update(Content("\n").join(lines))

    def _show_artist(self, artist: SearchResult) -> None:
        self._show_metadata(artist, SearchCategory.ARTIST)
        self.add_class("browse-artist")
        self.query_one("#detail-shortcuts", Static).update(
            "[↑/↓] Select  [Enter] Open  [Esc] Back"
        )
        self.post_message(self.ContentChanged())

    def action_release_group(self, group: str) -> None:
        selected = ReleaseGroup(group)
        if selected is not self._release_group:
            self._reset_releases(selected)

    def _reset_releases(self, group: ReleaseGroup) -> None:
        self._detail_id += 1
        self.workers.cancel_group(self, "artist-releases")
        self._release_group = group
        self._releases.clear()
        self._release_uris.clear()
        self._release_offset = 0
        self._release_page_failed = False
        self._loading_releases = False
        rows = self.query_one("#artist-releases", OptionList)
        if self.screen.focused is rows:
            self._begin_detail_focus()
        rows.clear_options()
        self.post_message(self.ContentChanged())
        self.query_one("#release-groups", Static).update(
            Text.assemble(
                ("[a] Albums", "bold" if group is ReleaseGroup.ALBUM else ""),
                "  ",
                ("[s] Singles", "bold" if group is ReleaseGroup.SINGLE else ""),
            )
        )
        if (
            self.artist_releases is None
            or self._artist is None
            or self._artist.uri is None
        ):
            self.query_one("#release-status", LoadingStatus).update(
                "Artist releases unavailable."
            )
            self._finish_detail_focus()
        else:
            self._request_releases()

    def _request_releases(self) -> None:
        if (
            self._loading_releases
            or self._release_offset is None
            or self._artist is None
            or self._artist.uri is None
            or self.artist_releases is None
        ):
            return
        self._loading_releases = True
        self._release_page_failed = False
        self._load_releases(
            self._artist.uri, self._release_group, self._release_offset, self._detail_id
        )

    @work(exclusive=True, group="artist-releases")
    async def _load_releases(
        self, uri: str, group: ReleaseGroup, offset: int, detail_id: int
    ) -> None:
        status = self.query_one("#release-status", LoadingStatus)
        try:
            with status.loading(f"Loading {group.label.lower()}…"):
                page = await self.artist_releases(uri, group, offset)
        except SpotifyError as error:
            if detail_id == self._detail_id:
                self._release_page_failed = True
                message = str(error)
                if isinstance(error, SignInRequired):
                    self.playback.needs_sign_in = True
                    message += " Return to Now Playing and press r to authorize."
                status.update(f"{message} [r] Retry")
                self._finish_detail_focus()
            return
        finally:
            if detail_id == self._detail_id:
                self._loading_releases = False
        if detail_id != self._detail_id:
            return
        self._release_offset = page.next_offset
        options = []
        for release in page.releases:
            if not release.uri or release.uri in self._release_uris:
                continue
            self._release_uris.add(release.uri)
            self._releases.append(release)
            date = dict(release.metadata).get("Released", "")
            year = f" · {date[:4]}" if date[:4].isdigit() and len(date) >= 4 else ""
            options.append(Option(Text(f"  {release.name}{year}")))
        rows = self.query_one("#artist-releases", OptionList)
        rows.add_options(options)
        if not options and page.next_offset is not None:
            self._request_releases()
            return
        status.update("" if self._releases else f"No {group.label.lower()} found.")
        if self._releases and rows.highlighted is None:
            rows.highlighted = 0
        self._finish_detail_focus(rows if self._releases else None)

    def _request_tracks(self) -> None:
        if (
            self._loading_tracks
            or self._next_offset is None
            or self.context_tracks is None
            or self._context_uri is None
        ):
            return
        self._loading_tracks = True
        self._track_page_failed = False
        self._load_tracks(self._context_uri, self._next_offset, self._detail_id)

    def on_paged_option_list_near_end(self, event: PagedOptionList.NearEnd) -> None:
        if (
            not self.display
            or self.app.screen_stack[-1:] != [self.screen]
            or event.loaded_count != event.rows.option_count
        ):
            return
        if (
            self.has_class("browse-tracks")
            and event.rows.id == "detail-tracks"
            and not self._track_page_failed
        ):
            self._request_tracks()
        elif (
            self.has_class("browse-artist")
            and event.rows.id == "artist-releases"
            and not self._release_page_failed
        ):
            self._request_releases()

    def retry_detail_page(self) -> None:
        if self.has_class("browse-artist") and self._release_page_failed:
            self._request_releases()
        elif self.has_class("browse-tracks") and self._track_page_failed:
            self._request_tracks()

    def opened_album(self) -> SearchResult | None:
        if (
            self.display
            and self.has_class("browse-tracks")
            and self._detail_category is SearchCategory.ALBUM
        ):
            return self._detail_result
        return None

    def selected_album(self, rows: OptionList) -> SearchResult | None:
        selected = self.catalog_selection(rows)
        return selected[1] if selected and selected[0] is SearchCategory.ALBUM else None

    def opened_playlist(self) -> tuple[int, SearchResult] | None:
        if (
            self.display
            and self.has_class("browse-tracks")
            and self._detail_category is SearchCategory.PLAYLIST
            and self._detail_result
        ):
            return self._detail_id, self._detail_result
        return None

    def selected_playlist(self) -> tuple[int, SearchResult] | None:
        return None if self._loading_tracks else self.opened_playlist()

    def show_library_removal_shortcut(self) -> None:
        self.query_one("#detail-shortcuts", Static).update(
            "[↑/↓] Select  [Enter] Play  [Esc] Back  [P] Play playlist\n"
            "[d] Remove song (editable playlists)  [↑ at first song] Focus header\n"
            "[Shift+D] Remove playlist in focused pane"
        )

    def set_playlist_owner_name(self, detail_id: int, name: str) -> None:
        playlist = self.opened_playlist()
        if playlist is not None and playlist[0] == detail_id:
            result = replace(playlist[1], byline=name)
            self._detail_result = result
            self._update_track_header(
                result, SearchCategory.PLAYLIST, self._detail_total
            )

    def playlist_track_removed(self, detail_id: int, index: int, total: int) -> None:
        if detail_id != self._detail_id:
            return
        rows = self.query_one(TrackList)
        rows.remove_track(index)
        if self._next_offset is not None:
            self._next_offset -= 1
            if self._next_offset >= total:
                self._next_offset = None
        self._update_track_header(self._detail_result, SearchCategory.PLAYLIST, total)
        if not rows.tracks and self._next_offset is None:
            self.query_one("#detail-status", LoadingStatus).update("No tracks found.")
        elif not any(track.result.uri for track in rows.tracks):
            self._request_tracks()

    def refresh_open_playlist(self, uri: str) -> None:
        if (
            not self.display
            or not self.has_class("browse-tracks")
            or self._context_uri != uri
            or self._loading_tracks
            or self._next_offset is not None
        ):
            return
        rows = self.query_one(TrackList)
        # Additions append, so existing positions and the selected row stay valid.
        self._next_offset = rows.tracks[-1].position + 1 if rows.tracks else 0
        self._request_tracks()

    def _begin_detail_focus(self) -> None:
        self.pending_detail_focus = True
        self.screen.set_focus(self.query_one("#detail-info"), scroll_visible=False)

    def _finish_detail_focus(self, rows: OptionList | None = None) -> None:
        if not self.pending_detail_focus:
            return
        self.pending_detail_focus = False
        if (
            rows is not None
            and self.screen.focused is self.query_one("#detail-info")
            and self.app.screen_stack[-1:] == [self.screen]
        ):
            self.screen.set_focus(rows, scroll_visible=False)
        else:
            self.post_message(self.ContentChanged())

    @work(exclusive=True, group="context-tracks")
    async def _load_tracks(self, uri: str, offset: int, detail_id: int) -> None:
        status = self.query_one("#detail-status", LoadingStatus)
        try:
            with status.loading("Loading tracks…"):
                page = await self.context_tracks(uri, offset)
        except SpotifyError as error:
            if detail_id == self._detail_id:
                self._track_page_failed = True
                message = str(error)
                if isinstance(error, SignInRequired):
                    self.playback.needs_sign_in = True
                    message += " Return to Now Playing and press r to authorize."
                status.update(f"{message} [r] Retry")
                self._finish_detail_focus()
            return
        finally:
            if detail_id == self._detail_id:
                self._loading_tracks = False
        if detail_id != self._detail_id:
            return
        self._next_offset = page.next_offset
        rows = self.query_one(TrackList)
        rows.append_tracks(page.tracks)
        if page.total is not None and self._detail_result and self._detail_category:
            self._update_track_header(
                self._detail_result, self._detail_category, page.total
            )
        if not rows.tracks:
            status.update("No tracks found.")
        elif not any(track.result.uri for track in rows.tracks):
            status.update("No playable tracks on the loaded pages.")
        else:
            status.update("")
            if (
                rows.highlighted is None
                or rows.get_option_at_index(rows.highlighted).disabled
            ):
                rows.highlighted = next(
                    index for index, track in enumerate(rows.tracks) if track.result.uri
                )
            self._finish_detail_focus(rows)
        if not page.tracks and page.next_offset is not None:
            self._request_tracks()
        elif (
            rows.highlighted is None
            or rows.get_option_at_index(rows.highlighted).disabled
        ):
            self._finish_detail_focus()

    def action_play_playlist(self) -> None:
        if self._context_uri and self._context_uri.startswith("spotify:playlist:"):
            self._start_context(ContextPlayback(self._context_uri))

    def _start_context(self, target: ContextPlayback | None) -> None:
        if self._playing or target is None:
            return
        self._playing = True
        self.query_one("#detail-status", LoadingStatus).update("Starting playback…")
        self.app.run_worker(self._play_context(target, self._detail_id))

    async def _play_context(self, target: ContextPlayback, detail_id: int) -> None:
        try:
            accepted = await self.playback.play_track(target)
            if self.is_mounted and self.app.screen_stack[-1:] == [self.screen]:
                self._show_playback()
                if detail_id == self._detail_id:
                    self.query_one("#detail-status", LoadingStatus).update(
                        self.playback.message
                        or ("" if accepted else "Playback unavailable.")
                    )
        finally:
            self._playing = False

    async def _play_track(self, uri: str, search_id: int) -> None:
        try:
            accepted = await self.playback.play_track(uri)
            if self.is_mounted and self.app.screen_stack[-1:] == [self.screen]:
                self._show_playback()
                if search_id == self._search_id:
                    self.query_one("#search-status", LoadingStatus).update(
                        self.playback.message
                        or ("" if accepted else "Playback unavailable.")
                    )
        finally:
            self._playing = False

    def _show_playback(self) -> None:
        self.screen.query_one(MiniPlayer).sync()
