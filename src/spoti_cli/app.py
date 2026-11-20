import asyncio
import os

import httpx
from textual.app import App
from textual.binding import Binding

from .playback import FakePlayback, LivePlayback
from .screens.now_playing import NowPlaying
from .screens.search import CatalogSearch
from .spotify.auth import SpotifyAuth, TokenStore
from .spotify.client import SpotifyClient


class SpotiApp(App[None]):
    TITLE = "Spoti CLI"
    CSS_PATH = "app.tcss"
    ENABLE_COMMAND_PALETTE = False
    BINDINGS = [Binding("q", "quit", "Quit")]

    def __init__(
        self,
        playback: FakePlayback | LivePlayback | None = None,
        search_catalog: CatalogSearch | None = None,
    ) -> None:
        super().__init__()
        self.playback = playback if playback is not None else FakePlayback()
        self.search_catalog = search_catalog

    def on_mount(self) -> None:
        self.push_screen(NowPlaying(self.playback, self.search_catalog))


def main() -> None:
    asyncio.run(run_live())


async def run_live() -> None:
    client_id = os.environ.get("SPOTIFY_CLIENT_ID", "").strip()
    async with httpx.AsyncClient(timeout=httpx.Timeout(8, connect=3)) as http:
        playback = LivePlayback()
        search_catalog = None
        if client_id:
            auth = SpotifyAuth(http, client_id, TokenStore(client_id))
            client = SpotifyClient(http, auth)
            playback = LivePlayback(
                client.get_playback, auth.sign_in, client.send_command
            )
            search_catalog = client.search
        await SpotiApp(playback, search_catalog).run_async()
