import asyncio
import os
import socket
import sys
from collections.abc import Awaitable, Callable

import httpx
from textual import work
from textual.app import App
from textual.binding import Binding
from textual.widgets import Input, TextArea

from .playback import FakePlayback, LivePlayback
from .screens.browser import Browser
from .screens.library import SavedItems
from .screens.now_playing import NowPlaying
from .screens.search import ArtistReleases, CatalogSearch, ContextTracks
from .screens.shortcut_help import ShortcutHelp
from .screens.sign_in import SignIn
from .spotify.auth import SpotifyAuth, TokenStore
from .spotify.client import SpotifyClient
from .spotify.desktop import DesktopDiscovery, start_desktop
from .theme import SPOTI_THEME, THEME_VARIABLES


class SpotiApp(App[None]):
    TITLE = "Spoti CLI"
    CSS_PATH = "app.tcss"
    ENABLE_COMMAND_PALETTE = False
    BINDINGS = [
        Binding("q", "quit", "Quit"),
        Binding("question_mark", "shortcut_help", "Keyboard shortcuts"),
    ]

    def __init__(
        self,
        playback: FakePlayback | LivePlayback | None = None,
        search_catalog: CatalogSearch | None = None,
        context_tracks: ContextTracks | None = None,
        artist_releases: ArtistReleases | None = None,
        saved_items: SavedItems | None = None,
        *,
        desktop_startup: Callable[[], Awaitable[str | None]] | None = None,
        playlist_client: SpotifyClient | None = None,
        likes_client: SpotifyClient | None = None,
        artwork_http: httpx.AsyncClient | None = None,
    ) -> None:
        super().__init__(ansi_color=True)
        self.register_theme(SPOTI_THEME)
        self.theme = SPOTI_THEME.name
        self.playback = playback if playback is not None else FakePlayback()
        self.search_catalog = search_catalog
        self.context_tracks = context_tracks
        self.artist_releases = artist_releases
        self.saved_items = saved_items
        self.desktop_startup = desktop_startup
        self.playlist_client = playlist_client
        self.likes_client = likes_client
        self.artwork_http = artwork_http

    def get_theme_variable_defaults(self) -> dict[str, str]:
        return {**super().get_theme_variable_defaults(), **THEME_VARIABLES}

    def on_mount(self) -> None:
        if isinstance(self.playback, LivePlayback):
            self.install_screen(
                Browser(
                    self.playback,
                    self.search_catalog,
                    self.context_tracks,
                    self.artist_releases,
                    self.saved_items,
                ),
                "browser",
            )
        self.push_screen(NowPlaying(self.playback, self.artwork_http))
        if isinstance(self.playback, LivePlayback):
            self.open_browser()
        if self.desktop_startup is not None:
            self._start_desktop(self.desktop_startup)

    @work
    async def _start_desktop(
        self, startup: Callable[[], Awaitable[str | None]]
    ) -> None:
        if warning := await startup():
            self.notify(warning, title="Spotify desktop", severity="warning")

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool:
        if action == "shortcut_help":
            return isinstance(self.screen, (NowPlaying, Browser)) and not isinstance(
                self.screen.focused, (Input, TextArea)
            )
        return super().check_action(action, parameters)

    def action_shortcut_help(self) -> None:
        screen = self.screen
        self.push_screen(
            ShortcutHelp(
                screen,
                artist_releases=isinstance(screen, Browser)
                and screen.search.display
                and screen.search.has_class("browse-artist"),
            )
        )

    def show_sign_in_link(
        self, url: str, cancel: Callable[[], None]
    ) -> Callable[[], None]:
        dialog = SignIn(url)

        def closed(completed: bool | None) -> None:
            if not completed:
                cancel()

        def hide() -> None:
            if self.screen_stack[-1:] == [dialog]:
                dialog.dismiss(True)

        self.push_screen(dialog, closed)
        return hide

    def open_browser(self) -> None:
        browser = self.get_screen("browser", Browser)
        self.push_screen(browser)
        browser.call_after_refresh(browser.sync_playback)

    def sync_browser_playback(self) -> None:
        if isinstance(self.screen, Browser) and self.screen.is_mounted:
            self.screen.sync_playback()


def main() -> None:
    asyncio.run(run_live())


async def run_live() -> None:
    client_id = os.environ.get("SPOTIFY_CLIENT_ID", "").strip()
    autostart = os.environ.get("SPOTI_CLI_AUTOSTART", "1").strip() != "0"
    async with httpx.AsyncClient(timeout=httpx.Timeout(8, connect=3)) as http:
        playback = LivePlayback()
        search_catalog = None
        context_tracks = None
        artist_releases = None
        saved_items = None
        discover_computers = None
        client = None
        auth = None
        desktop = (
            DesktopDiscovery(socket.gethostname())
            if sys.platform.startswith("linux")
            else None
        )
        if client_id:
            auth = SpotifyAuth(http, client_id, TokenStore(client_id))
            client = SpotifyClient(http, auth, desktop=desktop)
            playback = LivePlayback(
                client.get_playback, auth.sign_in, client.send_command
            )
            search_catalog = client.search
            context_tracks = client.get_context_tracks
            artist_releases = client.get_artist_releases
            saved_items = client.get_saved_items
            discover_computers = client.get_computer_device_ids
        try:
            app = SpotiApp(
                playback,
                search_catalog,
                context_tracks,
                artist_releases,
                saved_items,
                desktop_startup=lambda: start_desktop(
                    discover_computers, desktop, launch=autostart
                ),
                playlist_client=client,
                likes_client=client,
                artwork_http=http,
            )
            if auth is not None:
                auth.show_link = app.show_sign_in_link
            await app.run_async()
        finally:
            if auth is not None:
                await auth.finish_refresh(timeout=3)
