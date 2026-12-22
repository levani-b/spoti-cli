import asyncio
from collections import OrderedDict
from functools import lru_cache
from io import BytesIO

import httpx
from PIL import Image
from rich.color import Color
from rich.style import Style
from rich.text import Text
from textual import work
from textual.events import Resize
from textual.worker import get_current_worker

from ..theme import GOLD, TEXT_MUTED
from .loading import LoadingStatus

_MAX_COLUMNS = 28
_PIXELS_PER_CELL = 2
_MAX_ATTEMPTS = 3

# Original pixel art. Dots let the terminal background show through.
_PIXELS = (
    "....bbbb....",
    "..bbggggbb..",
    ".bggbbbbggb.",
    ".bggbbbbggb.",
    "..bbggggbb..",
    "....bbbb....",
)
_PALETTE = {"b": TEXT_MUTED, "g": GOLD, ".": None}


@lru_cache(maxsize=12)
def _placeholder(width: int) -> Text:
    source_width, source_height = len(_PIXELS[0]), len(_PIXELS)
    # A terminal cell is approximately twice as tall as it is wide.
    rows = max(1, round(source_height * width / (_PIXELS_PER_CELL * source_width)))
    height = _PIXELS_PER_CELL * rows
    result = Text()
    for y in range(0, height, 2):
        if y:
            result.append("\n")
        top_row = _PIXELS[y * source_height // height]
        bottom_row = _PIXELS[(y + 1) * source_height // height]
        for x in range(width):
            index = x * source_width // width
            top, bottom = _PALETTE[top_row[index]], _PALETTE[bottom_row[index]]
            if top:
                result.append("▀", Style(color=top, bgcolor=bottom))
            elif bottom:
                result.append("▄", Style(color=bottom))
            else:
                result.append(" ")
    return result


def _decode(data: bytes) -> Image.Image:
    with Image.open(BytesIO(data)) as image:
        if image.width * image.height > 4_000_000:
            raise ValueError("Artwork exceeds the pixel limit")
        image.thumbnail((_MAX_COLUMNS, _MAX_COLUMNS), Image.Resampling.LANCZOS)
        return image.convert("RGB")


@lru_cache(maxsize=96)
def _cover(size: tuple[int, int], rgb: bytes, width: int) -> Text:
    image = Image.frombytes("RGB", size, rgb)
    scale = min(width / image.width, width / image.height)
    columns = max(1, round(image.width * scale))
    rows = max(1, round(image.height * scale / _PIXELS_PER_CELL))
    pixels = image.resize((columns, 2 * rows), Image.Resampling.LANCZOS)
    result = Text()
    for y in range(rows):
        if y:
            result.append("\n")
        for x in range(columns):
            top = Color.from_rgb(*pixels.getpixel((x, 2 * y)))
            bottom = Color.from_rgb(*pixels.getpixel((x, 2 * y + 1)))
            result.append("▀", Style(color=top, bgcolor=bottom))
    return result


class AlbumArtwork(LoadingStatus):
    """Show the current cover or locally drawn placeholder in terminal cells."""

    def __init__(self, http: httpx.AsyncClient | None = None, *, id: str) -> None:
        super().__init__(id=id)
        self._http = http
        self._art_width = 0
        self._url: str | None = None
        self._attempts = 0
        self._retry = False
        self._images: OrderedDict[str, Image.Image] = OrderedDict()

    def on_resize(self, event: Resize) -> None:
        self.fit(self.screen.size.height)

    def fit(self, terminal_rows: int) -> None:
        # Reserve room for playback information and controls when space is tight.
        row_limit = max(1, terminal_rows - 11)
        width = min(self.content_size.width, row_limit * _PIXELS_PER_CELL, _MAX_COLUMNS)
        width = max(1, width - width % _PIXELS_PER_CELL)
        if width != self._art_width:
            self._art_width = width
            self.styles.height = max(1, width // _PIXELS_PER_CELL)
            self._draw()

    def show_url(self, url: str | None) -> None:
        if self._http is None:
            return
        if url == self._url:
            if url and self._retry and self._attempts < _MAX_ATTEMPTS:
                self._load(self._http, url)
            return
        self._attempts = 0
        self._retry = False
        self.workers.cancel_group(self, "cover")
        self.stop_loading()
        self._url = url
        self._draw()
        if url in self._images:
            self._images.move_to_end(url)
        elif url:
            self._load(self._http, url)

    def _draw(self) -> None:
        if not self._art_width or self.is_loading:
            return
        image = self._images.get(self._url)
        art = (
            _cover(image.size, image.tobytes(), self._art_width)
            if image is not None
            else _placeholder(self._art_width)
        )
        self.update(art.copy())

    @work(group="cover", exclusive=True)
    async def _load(self, http: httpx.AsyncClient, url: str) -> None:
        data = bytearray()
        self._attempts += 1
        self._retry = False
        try:
            with self.loading(""):
                async with http.stream(
                    "GET", url, timeout=5, follow_redirects=False
                ) as response:
                    response.raise_for_status()
                    async for chunk in response.aiter_bytes():
                        if len(data) + len(chunk) > 2_000_000:
                            raise ValueError("Artwork exceeds the byte limit")
                        data.extend(chunk)
                image = await asyncio.to_thread(_decode, bytes(data))
        except (
            httpx.HTTPError,
            httpx.InvalidURL,
            ValueError,
            OSError,
            Image.DecompressionBombError,
        ) as error:
            if self._url == url and not get_current_worker().is_cancelled:
                # A bad image stays bad, but a failed download may work next time.
                self._retry = isinstance(error, httpx.HTTPError)
                self._draw()
            return
        if self._url != url or get_current_worker().is_cancelled:
            return
        self._images[url] = image
        if len(self._images) > 8:
            self._images.popitem(last=False)
        self._draw()
