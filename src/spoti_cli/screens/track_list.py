import random
from dataclasses import dataclass, replace

from rich.console import Console, ConsoleOptions, RenderResult
from rich.segment import Segment
from rich.style import Style
from rich.text import Text
from textual.geometry import Region
from textual.message import Message
from textual.strip import Strip
from textual.style import Style as VisualStyle
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option

from ..spotify.search import ContextTrack, SearchResult
from ..theme import BORDER_MUTED, PLAYING_GREEN, PLAYING_MUTED, TEXT_MUTED
from .mini_player import format_time

PLAYING_STYLE = Style(color=PLAYING_GREEN)
PAUSED_STYLE = Style(color=PLAYING_MUTED)
MUTED_STYLE = Style(color=TEXT_MUTED)
EQUALIZER_LEVELS = "▁▂▃▄▅▆▇█"
PAUSED_EQUALIZER = "▂▂▂"
_TITLE_SPAN = Style(meta={"track_title": True})
_MUTED_SPAN = Style(meta={"track_muted": True})
# Rows narrower than this drop the Artist column so titles keep their room.
_ARTIST_MIN_WIDTH = 46
_CURSOR_WIDTH = 1
_TRACK_MARKER_WIDTH = 4
_COLUMN_GAP = " "
_TRACK_PREFIX_WIDTH = _CURSOR_WIDTH + _TRACK_MARKER_WIDTH + len(_COLUMN_GAP)


def option_index(strip: Strip) -> int | None:
    first = next(iter(strip), None)
    return first.style.meta.get("option") if first and first.style else None


@dataclass(frozen=True)
class TrackColumns:
    song: str
    artist: str
    length: str
    marker: str = ""

    def __rich_console__(
        self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        width = options.max_width
        length = min(width, 6)
        show_artist = width >= _ARTIST_MIN_WIDTH
        gaps = 2 if show_artist else 1
        available = max(
            0, width - length - _TRACK_PREFIX_WIDTH - gaps * len(_COLUMN_GAP)
        )
        artist = available * 2 // 5 if show_artist else 0
        song = available - artist
        prefix = " " * _CURSOR_WIDTH + self.marker.center(_TRACK_MARKER_WIDTH)
        prefix += _COLUMN_GAP
        line = Text(prefix, no_wrap=True, overflow="crop")
        cells = [(self.song, song, _TITLE_SPAN)]
        if show_artist:
            cells.append((self.artist, artist, _MUTED_SPAN))
        for value, size, span in cells:
            cell = Text(" ".join(value.split()))
            cell.truncate(size, overflow="ellipsis", pad=True)
            cell.stylize(span)
            line.append(cell)
            line.append(_COLUMN_GAP)
        line.append(self.length.rjust(length), _MUTED_SPAN)
        line.truncate(width, overflow="crop")
        yield line


class TrackHeaders(Static):
    def __init__(self, *, id: str) -> None:
        super().__init__(
            TrackColumns("Song", "Artist", "Length", marker="#"),
            id=id,
            classes="track-columns",
        )

    def render_line(self, y: int) -> Strip:
        if y != 1:
            return super().render_line(y)
        region = self.content_region
        panel = self.screen.query_one("#browser-content").region
        # Count the space the containing view already leaves beside the borders.
        left = max(0, panel.x + 2 - region.x)
        right = max(0, region.right - (panel.right - 2))
        rule_width = region.width - left - right
        if rule_width <= 0:
            return Strip.blank(region.width)
        return Strip(
            [
                Segment(
                    " " * left + "─" * rule_width + " " * right,
                    self.rich_style + Style(color=BORDER_MUTED),
                )
            ],
            region.width,
        )


class TrackOption(Option):
    def __init__(self, result: SearchResult, duration_ms: int | None) -> None:
        prompt = TrackColumns(
            result.name,
            result.byline,
            format_time(duration_ms // 1000) if duration_ms is not None else "",
        )
        super().__init__(prompt, disabled=not result.uri)
        self.uri = result.uri


class Equalizer:
    """Three bars that each drift one or two levels per step, so motion looks smooth."""

    def __init__(self, rng: random.Random | None = None) -> None:
        self._random = rng or random.Random()
        self.levels = [2, 5, 1]

    @property
    def frame(self) -> str:
        return "".join(EQUALIZER_LEVELS[level] for level in self.levels)

    def step(self) -> str:
        top = len(EQUALIZER_LEVELS) - 1
        for index, level in enumerate(self.levels):
            delta = self._random.choice((-2, -1, 1, 2))
            # Bounce off the ends so every bar always moves.
            moved = level + delta
            self.levels[index] = moved if 0 <= moved <= top else level - delta
        return self.frame


def _cell_segment(segment: Segment, playing: bool) -> Segment:
    meta = segment.style.meta if segment.style else {}
    if playing and meta.get("track_title"):
        return Segment(segment.text, segment.style + PLAYING_STYLE)
    if meta.get("track_muted"):
        return Segment(segment.text, segment.style + MUTED_STYLE)
    return segment


class PlayingRows(OptionList):
    show_marker_without_focus = False
    _playing_uri: str | None = None
    _equalizer = PAUSED_EQUALIZER
    _equalizer_live = False
    _equalizer_line: int | None = None

    def show_playing(self, uri: str | None) -> None:
        if self._playing_uri != uri:
            self._playing_uri = uri
            self._equalizer_line = None
            self.refresh()

    def show_equalizer(self, frame: str, live: bool) -> bool:
        """Redraw only the playing row's line; report whether that row is visible."""
        changed = (frame, live) != (self._equalizer, self._equalizer_live)
        self._equalizer, self._equalizer_live = frame, live
        y = self._playing_line()
        if y is not None and changed:
            self.refresh(Region(0, y, self.size.width, 1))
        return y is not None

    def _playing_line(self) -> int | None:
        if not self._playing_uri or not self.is_on_screen:
            return None
        height = self.scrollable_content_region.height
        cached = self._equalizer_line
        if (
            cached is not None
            and cached < height
            and self._playing_row(super().render_line(cached))
        ):
            return cached
        self._equalizer_line = None
        for y in range(height):
            if self._playing_row(super().render_line(y)):
                self._equalizer_line = y
                break
        return self._equalizer_line

    def _playing_row(self, strip: Strip) -> bool:
        index = option_index(strip)
        if index is None or not self._playing_uri:
            return False
        option = self.get_option_at_index(index)
        return isinstance(option, TrackOption) and option.uri == self._playing_uri

    def _cursor_visible(self) -> bool:
        return self.show_marker_without_focus or self.screen.focused is self

    def _selection_visible(self) -> bool:
        return self._cursor_visible() and self.app.screen_stack[-1:] == [self.screen]

    def get_visual_style(
        self, *component_classes: str, partial: bool = False
    ) -> VisualStyle:
        highlighted = "option-list--option-highlighted"
        if highlighted in component_classes and not self._selection_visible():
            component_classes = tuple(
                name for name in component_classes if name != highlighted
            )
        return super().get_visual_style(*component_classes, partial=partial)

    def render_line(self, y: int) -> Strip:
        strip = super().render_line(y)
        index = option_index(strip)
        if index is None:
            return strip
        option = self.get_option_at_index(index)
        if (
            index == self.highlighted
            and not option.disabled
            and self._selection_visible()
            and (y == 0 or option_index(super().render_line(y - 1)) != index)
        ):
            strip = Strip.join(
                (
                    Strip([Segment(">", next(iter(strip)).style)], _CURSOR_WIDTH),
                    strip.crop(_CURSOR_WIDTH),
                )
            )
        if isinstance(option, TrackOption) and strip.cell_length > _CURSOR_WIDTH:
            # Five-digit positions can use the spacer while the title stays fixed.
            marker_end = min(_TRACK_PREFIX_WIDTH, strip.cell_length)
            marker_width = marker_end - _CURSOR_WIDTH
            style = next(iter(strip.crop(_CURSOR_WIDTH, marker_end))).style or Style()
            playing = self._playing_row(strip)
            if playing:
                # Right-aligned like the numbers, so the column stays put.
                marker = self._equalizer.rjust(_TRACK_MARKER_WIDTH)
                style += PLAYING_STYLE if self._equalizer_live else PAUSED_STYLE
            else:
                number = str(index + 1)
                number_label = (
                    f"{number}." if len(number) <= _TRACK_MARKER_WIDTH else number
                )
                marker = number_label.rjust(_TRACK_MARKER_WIDTH)
                style += MUTED_STYLE
            tail = Strip(
                _cell_segment(segment, playing) for segment in strip.crop(marker_end)
            )
            marker_strip = Strip(
                [Segment(marker.ljust(marker_width)[:marker_width], style)]
            )
            strip = Strip.join((strip.crop(0, _CURSOR_WIDTH), marker_strip, tail))
        return strip


class PagedOptionList(PlayingRows):
    class NearEnd(Message):
        def __init__(self, rows: "PagedOptionList") -> None:
            super().__init__()
            self.rows = rows
            self.loaded_count = rows.option_count

    def __init__(self, *, id: str, compact: bool = False) -> None:
        self._previous_highlight: int | None = None
        super().__init__(id=id, compact=compact)

    def watch_highlighted(self, highlighted: int | None) -> None:
        super().watch_highlighted(highlighted)
        previous, self._previous_highlight = self._previous_highlight, highlighted
        if (
            previous is not None
            and highlighted is not None
            and highlighted > previous
            and highlighted >= self.option_count - 3
        ):
            self.post_message(self.NearEnd(self))

    def action_cursor_down(self) -> None:
        start = self.highlighted + 1 if self.highlighted is not None else 0
        for index in range(start, self.option_count):
            if not self.get_option_at_index(index).disabled:
                self.highlighted = index
                return
        if self.option_count:
            self.post_message(self.NearEnd(self))

    def watch_scroll_y(self, old_value: float, new_value: float) -> None:
        super().watch_scroll_y(old_value, new_value)
        if new_value > old_value and new_value >= self.max_scroll_y - 3:
            self.post_message(self.NearEnd(self))


class TrackList(PagedOptionList):
    def __init__(self, *, id: str = "detail-tracks") -> None:
        super().__init__(id=id, compact=True)
        self.tracks: list[ContextTrack] = []

    def reset(self) -> None:
        self.tracks.clear()
        self.clear_options()
        self.scroll_home(animate=False)

    def remove_track(self, index: int) -> None:
        scroll_y = self.scroll_y
        selected = self.highlighted
        self.tracks.pop(index)
        for position in range(index, len(self.tracks)):
            track = self.tracks[position]
            self.tracks[position] = replace(track, position=track.position - 1)
        self.remove_option_at_index(index)
        if selected is not None and selected != index:
            self.highlighted = selected - (selected > index)
        else:
            self.highlighted = min(
                (i for i, option in enumerate(self.options) if not option.disabled),
                key=lambda i: (abs(i - index + (i >= index)), i < index),
                default=None,
            )
        if self.highlighted is not None:
            scroll_y = min(scroll_y, self.highlighted)
        self.scroll_to(y=scroll_y, animate=False, immediate=True)

    def append_tracks(self, tracks: list[ContextTrack]) -> None:
        self.tracks.extend(tracks)
        self.add_options(
            TrackOption(track.result, track.duration_ms) for track in tracks
        )
