from dataclasses import dataclass, replace

from rich.console import Console, ConsoleOptions, RenderResult
from rich.segment import Segment
from rich.style import Style
from rich.text import Text
from textual.geometry import Region
from textual.message import Message
from textual.strip import Strip
from textual.style import Style as VisualStyle
from textual.widgets import OptionList
from textual.widgets.option_list import Option

from ..spotify.search import ContextTrack
from ..theme import ACTIVE_GREEN
from .mini_player import format_time

PLAYING_STYLE = Style(color=ACTIVE_GREEN)
_TITLE_SPAN = Style(meta={"track_title": True})
_EQUALIZER_FRAMES = ("▂▅▃", "▄▂▆", "▆▄▂", "▃▆▄")
_EQUALIZER_WIDTH = len(_EQUALIZER_FRAMES[0])
_TRACK_PREFIX = " " * (2 + _EQUALIZER_WIDTH + 1)


def option_index(strip: Strip) -> int | None:
    first = next(iter(strip), None)
    return first.style.meta.get("option") if first and first.style else None


@dataclass(frozen=True)
class TrackColumns:
    song: str
    artist: str
    length: str

    def __rich_console__(
        self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        width = options.max_width
        length = min(width, 6)
        available = max(0, width - length - len(_TRACK_PREFIX) - 2)
        artist = available * 2 // 5
        song = available - artist
        line = Text(_TRACK_PREFIX, no_wrap=True, overflow="crop")
        for index, (value, size) in enumerate(
            ((self.song, song), (self.artist, artist))
        ):
            cell = Text(" ".join(value.split()))
            cell.truncate(size, overflow="ellipsis", pad=True)
            if index == 0:
                cell.stylize(_TITLE_SPAN)
            line.append(cell)
            line.append(" ")
        line.append(self.length.rjust(length))
        line.truncate(width, overflow="crop")
        yield line


class TrackOption(Option):
    def __init__(
        self,
        prompt: Text | TrackColumns,
        uri: str | None,
        *,
        title: str = "",
        disabled: bool = False,
    ) -> None:
        if isinstance(prompt, Text):
            prompt = Text(_TRACK_PREFIX, no_wrap=True, overflow="crop") + prompt[2:]
            prompt.stylize(
                _TITLE_SPAN, len(_TRACK_PREFIX), len(_TRACK_PREFIX) + len(title)
            )
        super().__init__(prompt, disabled=disabled)
        self.uri = uri


class PlayingRows(OptionList):
    show_marker_without_focus = False
    _playing_uri: str | None = None
    _equalizer_frame = 0

    def show_playing(self, uri: str | None) -> None:
        if self._playing_uri != uri:
            self._playing_uri = uri
            self._equalizer_frame = 0
            self.refresh()

    def advance_equalizer(self, frame: int) -> None:
        frame %= len(_EQUALIZER_FRAMES)
        if not self._playing_uri or self._equalizer_frame == frame:
            return
        self._equalizer_frame = frame
        if not self.is_on_screen:
            return
        for y in range(self.scrollable_content_region.height):
            if self._playing_row(super().render_line(y)):
                self.refresh(Region(0, y, self.size.width, 1))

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
                (Strip([Segment(">", next(iter(strip)).style)], 1), strip.crop(1))
            )
        if strip.cell_length >= 2 + _EQUALIZER_WIDTH and self._playing_row(strip):
            prefix_end = 2 + _EQUALIZER_WIDTH
            style = next(iter(strip.crop(2, prefix_end))).style
            bars = Segment(
                _EQUALIZER_FRAMES[self._equalizer_frame],
                (style or Style()) + PLAYING_STYLE,
            )
            tail = Strip(
                Segment(segment.text, segment.style + PLAYING_STYLE)
                if segment.style and segment.style.meta.get("track_title")
                else segment
                for segment in strip.crop(prefix_end)
            )
            strip = Strip.join((strip.crop(0, 2), Strip([bars]), tail))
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
            TrackOption(
                TrackColumns(
                    track.result.name,
                    track.result.byline or "—",
                    format_time(track.duration_ms // 1000)
                    if track.duration_ms is not None
                    else "—",
                ),
                track.result.uri,
                disabled=not track.result.uri,
            )
            for track in tracks
        )
