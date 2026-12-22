import asyncio
import random
from time import time

import httpx
import pytest
from rich.cells import cell_len
from textual.widgets import OptionList, Static

from spoti_cli.app import SpotiApp
from spoti_cli.playback import LivePlayback, PlaybackSnapshot, Track
from spoti_cli.screens.track_list import (
    EQUALIZER_LEVELS,
    PAUSED_EQUALIZER,
    PAUSED_STYLE,
    PLAYING_STYLE,
    Equalizer,
    TrackList,
)
from spoti_cli.spotify.auth import RECENT_SCOPE, SCOPE, SpotifyAuth, Tokens, TokenStore
from spoti_cli.spotify.client import SpotifyClient
from spoti_cli.spotify.errors import SignInRequired, SpotifyError
from spoti_cli.spotify.search import (
    ContextTrack,
    LibraryPage,
    SearchCategory,
    SearchResult,
    TrackPage,
)
from spoti_cli.theme import ROW_HIGHLIGHT


async def test_sidebar_truncation_and_scroll_persist_when_changing_focus() -> None:
    async def saved(category, offset):
        return LibraryPage(
            [
                SearchResult(
                    f"Playlist {i:02} " + "long title " * 8,
                    "Hidden owner",
                    f"spotify:playlist:{i}",
                )
                for i in range(20)
            ],
            None,
        )

    app = SpotiApp(LivePlayback(), saved_items=saved)
    async with app.run_test(size=(80, 23)) as pilot:
        await pilot.pause()
        await app.workers.wait_for_complete()
        rows = app.screen.query_one("#list-playlist", OptionList)
        rows.focus()
        await pilot.press("end")
        await pilot.pause()
        assert rows.highlighted == 19
        assert rows.virtual_size.height == rows.option_count
        assert rows.styles.scrollbar_size_vertical == 0
        assert rows.scroll_offset.y > 0
        y = rows.highlighted - rows.scroll_offset.y
        visible = rows.render_line(y).text
        assert visible.startswith("> Playlist 19")
        assert "…" in visible and "Hidden owner" not in visible
        position = rows.scroll_offset
        await pilot.press("tab", "shift+tab")
        await pilot.pause()
        assert app.screen.focused is rows
        assert rows.highlighted == 19
        assert rows.scroll_offset == position


async def test_track_columns_scroll_pagination_and_external_playback() -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    offsets = []
    current = "0"

    async def saved(category, offset):
        assert category is SearchCategory.PLAYLIST
        return LibraryPage(
            [
                SearchResult(
                    "A playlist",
                    "Owner",
                    "spotify:playlist:abc",
                    (("Track count", "21"),),
                )
            ],
            None,
        )

    def entry(i):
        return ContextTrack(
            i,
            SearchResult(f"Song {i} " + "界" * 80, "Test Artist", f"spotify:track:{i}"),
            83000,
        )

    async def tracks(uri, offset):
        offsets.append(offset)
        if offset == 0:
            return TrackPage([entry(i) for i in range(20)], 20, 21)
        started.set()
        await release.wait()
        return TrackPage([entry(20)], None, 21)

    async def fetch():
        return PlaybackSnapshot(
            Track("Playing", "Test Artist", 83, f"spotify:track:{current}"), 2, True
        )

    app = SpotiApp(LivePlayback(fetch), context_tracks=tracks, saved_items=saved)
    async with app.run_test(size=(90, 23)) as pilot:
        await app.workers.wait_for_complete()
        await pilot.pause()
        await app.workers.wait_for_complete()
        app.screen.query_one("#list-playlist", OptionList).focus()
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        rows = app.screen.query_one("#detail-tracks", TrackList)
        header = app.screen.query_one("#track-columns", Static)
        header_region = header.region
        assert header.size.height == 2
        assert header.region.bottom == rows.region.y
        metadata = app.screen.query_one("#detail-metadata", Static)
        panel = app.screen.query_one("#browser-content")
        assert (
            metadata.content_region.x
            == header.content_region.x
            == rows.content_region.x
        )
        assert header.content_region.x == panel.region.x + 2
        assert header.content_region.right == panel.region.right - 2
        assert header.render_line(1).text == "─" * header.size.width
        first = rows.render_line(0)
        assert first.text.startswith(">") and "Song 0" in first.text
        assert (
            "…" in first.text and "Test Artist" in first.text and "1:23" in first.text
        )
        assert cell_len(first.text) == rows.scrollable_content_region.width
        assert rows.styles.scrollbar_size_vertical == 0
        labels = header.render_line(0).text
        assert labels.split() == ["#", "Song", "Artist", "Length"]
        assert labels.index("#") == 2
        assert labels.index("Song") == 6
        assert first.text[1:4].strip()
        assert first.text[5] == " "
        assert cell_len(first.text.split("Test Artist")[0]) == labels.index("Artist")
        assert any(
            segment.text.startswith("Song 0")
            and segment.style.color == PLAYING_STYLE.color
            for segment in first
        )
        await pilot.press("m")
        assert offsets == [0]
        rows.scroll_end(animate=False)
        await asyncio.wait_for(started.wait(), timeout=2)
        await pilot.press("end")
        y = rows.scroll_offset.y
        assert (
            app.screen.query_one("#detail-status", Static)
            .render()
            .plain.endswith("Loading tracks…")
        )
        await pilot.press("down", "down", "m")
        assert offsets == [0, 20]
        release.set()
        await app.workers.wait_for_complete()
        assert rows.option_count == 21
        last_line = rows.render_line(20 - rows.scroll_offset.y).text
        assert last_line[1:6] == " 21. "
        assert cell_len(last_line.split("Test Artist")[0]) == labels.index("Artist")
        assert rows.highlighted == 19
        assert rows.scroll_offset.y == y
        assert header.region.y == header_region.y
        current = "19"
        app.screen_stack[-2]._request_refresh()
        await app.workers.wait_for_complete()
        selected = rows.render_line(19 - rows.scroll_offset.y)
        assert selected.text.startswith(">") and "Song 19" in selected.text
        assert any(
            segment.style and segment.style.color == PLAYING_STYLE.color
            for segment in selected
        )
        assert any(
            segment.style
            and segment.style.bgcolor
            and segment.style.bgcolor.name == ROW_HIGHLIGHT
            for segment in selected
        )


async def test_recently_played_scope_response_and_playback(tmp_path) -> None:
    store = TokenStore("client-id", tmp_path)
    store.save(Tokens("token", "refresh", time() + 3600, SCOPE))
    calls = []
    played = []
    track = {
        "name": "History Song",
        "uri": "spotify:track:history",
        "artists": [{"name": "History Artist"}],
        "album": {"name": "History Album"},
        "duration_ms": 120000,
    }

    def respond(request):
        path = request.url.path
        calls.append(path)
        if path == "/v1/me/playlists":
            return httpx.Response(200, json={"items": [], "next": None})
        if path == "/v1/me/player/recently-played":
            assert dict(request.url.params) == {"limit": "29"}
            duplicate = {"played_at": "2026-11-22T15:00:00Z", "track": track}
            return httpx.Response(
                200,
                json={
                    "items": [
                        duplicate,
                        duplicate,
                        None,
                        {"played_at": "2026-11-22T14:00:00Z", "track": track},
                        {
                            "track": {
                                **track,
                                "name": "Unavailable",
                                "is_playable": False,
                            }
                        },
                    ]
                },
            )
        if path == "/v1/me/player/play":
            played.append(request.content)
            return httpx.Response(204)
        assert path == "/v1/me/player"
        return httpx.Response(200, json={"item": track, "is_playing": True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        client = SpotifyClient(http, SpotifyAuth(http, "client-id", store))
        app = SpotiApp(
            LivePlayback(client.get_playback, send=client.send_command),
            saved_items=client.get_saved_items,
        )
        async with app.run_test() as pilot:
            await pilot.pause()
            await app.workers.wait_for_complete()
            app.screen.query_one("#browser-sections", OptionList).focus()
            await pilot.press("end", "enter")
            await app.workers.wait_for_complete()
            rows = app.screen.query_one("#list-recent", TrackList)
            header = app.screen.query_one("#recent-columns", Static).render_line(0).text
            first = rows.render_line(0).text
            assert rows.option_count == 3
            assert rows.get_option_at_index(2).disabled
            assert first.startswith(">") and "History Song" in first
            assert rows.render_line(2).text[1:6].strip() == "3."
            assert header.index("#") == 2
            assert header.index("Artist") == first.index("History Artist")
            assert header.rstrip().endswith("Length")
            assert first.rstrip().endswith("2:00")
            assert "History Album" not in first
            assert any(
                segment.style and segment.style.color == PLAYING_STYLE.color
                for segment in rows.render_line(1)
            )
            await pilot.press("down", "enter")
            await app.workers.wait_for_complete()
            assert rows.highlighted == 1
            assert (
                rows.render_line(1).text.startswith(">")
                and "History Song" in rows.render_line(1).text
            )
    assert played == [b'{"uris":["spotify:track:history"]}']
    assert calls.count("/v1/me/player/recently-played") == 1

    store.save(
        Tokens(
            "old",
            "refresh",
            time() + 3600,
            " ".join(scope for scope in SCOPE.split() if scope != RECENT_SCOPE),
        )
    )
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(403))
    ) as http:
        client = SpotifyClient(http, SpotifyAuth(http, "client-id", store))
        with pytest.raises(SignInRequired, match="listening history"):
            await client.get_saved_items(SearchCategory.RECENT, 0)
        store.save(Tokens("new", "refresh", time() + 3600, SCOPE))
        client = SpotifyClient(http, SpotifyAuth(http, "client-id", store))
        with pytest.raises(SpotifyError, match="denied access"):
            await client.get_saved_items(SearchCategory.RECENT, 0)


def test_equalizer_bars_drift_one_or_two_levels() -> None:
    equalizer = Equalizer(random.Random(7))
    for _ in range(200):
        before = list(equalizer.levels)
        frame = equalizer.step()
        assert len(frame) == 3 and set(frame) <= set(EQUALIZER_LEVELS)
        assert all(1 <= abs(a - b) <= 2 for a, b in zip(before, equalizer.levels))


async def test_equalizer_tracks_uri_and_playback_state() -> None:
    track_id = "second"
    playing = True

    async def fetch():
        if track_id is None:
            return None
        return PlaybackSnapshot(
            Track("Same title", "Artist", 120, f"spotify:track:{track_id}"), 1, playing
        )

    async def search(query, category):
        return [
            SearchResult("Same title", "Same artist", uri=f"spotify:track:{key}")
            for key in ("first", "second", *map(str, range(3, 101)))
        ]

    app = SpotiApp(LivePlayback(fetch), search)
    async with app.run_test() as pilot:
        browser = app.screen
        await pilot.press("x", "enter")
        await app.workers.wait_for_complete()
        rows = browser.query_one("#search-results", OptionList)

        def bars(index):
            line = rows.render_line(index).text
            assert line[6:].startswith("Same title")
            return line[1:6].strip()

        def marker_style(index):
            return next(
                segment.style
                for segment in rows.render_line(index)
                if set(segment.text.strip()) & set(EQUALIZER_LEVELS)
            )

        def title_style(index):
            return next(
                segment.style
                for segment in rows.render_line(index)
                if segment.text.startswith("Same title")
            )

        assert bars(0) == "1."
        columns = browser.query_one("#search-track-columns", Static)
        header = columns.render_line(0).text
        assert header.split() == ["#", "Song", "Artist", "Length"]
        assert header.index("#") == 2 and header.index("Song") == 6
        assert header.index("Artist") == rows.render_line(0).text.index("Same artist")
        assert rows.render_line(0).text.startswith(">  1. Same title")
        assert rows.render_line(9).text.startswith("  10. Same title")
        assert title_style(0).color != PLAYING_STYLE.color
        assert title_style(1).color == PLAYING_STYLE.color
        frame = bars(1)
        assert len(frame) == 3 and set(frame) <= set(EQUALIZER_LEVELS)
        assert marker_style(1).color == PLAYING_STYLE.color
        frames = set()
        for _ in range(5):
            await pilot.pause(0.15)
            frames.add(bars(1))
        # The bars move at random, so a single later frame can match the first.
        assert len(frames) > 1
        # Right-aligned in the # column, ending where the number's dot does.
        assert rows.render_line(1).text[2:5] == bars(1)
        assert rows.render_line(1).text[5] == " "
        selection_style = next(iter(rows.render_line(0))).style
        await pilot.press("down")
        assert rows.render_line(1).text.startswith(">")
        assert rows.render_line(1).text[1:6] == " " + bars(1) + " "
        assert next(iter(rows.render_line(1))).style.color == selection_style.color
        assert title_style(1).bgcolor == selection_style.bgcolor
        assert title_style(1).color == PLAYING_STYLE.color
        assert bars(1).strip()

        timer = browser._equalizer_timer
        assert timer._active.is_set()
        await pilot.press("ctrl+g")
        hidden = bars(1)
        await pilot.pause(0.3)
        assert bars(1) == hidden
        assert not timer._active.is_set()
        await pilot.press("ctrl+g")
        assert app.screen is browser and rows.highlighted == 1

        playing = False
        await pilot.press("r")
        await app.workers.wait_for_complete()
        assert bars(1) == PAUSED_EQUALIZER
        assert marker_style(1).color == PAUSED_STYLE.color
        await pilot.pause(0.3)
        assert bars(1) == PAUSED_EQUALIZER
        assert title_style(1).color == PLAYING_STYLE.color

        track_id = "first"
        await pilot.press("r")
        await app.workers.wait_for_complete()
        assert bars(0) == PAUSED_EQUALIZER and bars(1) == "2."
        assert title_style(0).color == PLAYING_STYLE.color
        assert title_style(1).color != PLAYING_STYLE.color
        assert rows.highlighted == 1

        # Scrolled out of view, the playing row stops the timer.
        playing = True
        await pilot.press("r")
        await app.workers.wait_for_complete()
        await pilot.pause(0.2)
        assert timer._active.is_set()
        rows.scroll_to(y=60, animate=False, immediate=True)
        await pilot.pause(0.3)
        assert not timer._active.is_set()
        rows.scroll_to(y=0, animate=False, immediate=True)
        await pilot.pause(0.6)
        assert timer._active.is_set()

        track_id = None
        await pilot.press("r")
        await app.workers.wait_for_complete()
        assert (bars(0), bars(1)) == ("1.", "2.")
        assert title_style(0).color != PLAYING_STYLE.color

        await pilot.press("end")
        line = rows.render_line(99 - rows.scroll_offset.y).text
        assert line.startswith(">100.")
        assert line.index("Same title") == header.index("Song")
        assert line.index("Same artist") == header.index("Artist")
        await pilot.press("up")
        unselected = rows.render_line(99 - rows.scroll_offset.y).text
        assert unselected == " " + line[1:]

        await pilot.press("home", *("down",) * 9)
        tenth = rows.render_line(9 - rows.scroll_offset.y).text
        first = rows.render_line(-rows.scroll_offset.y).text
        assert tenth.startswith("> 10. Same title")
        assert first.startswith("   1. Same title")

        for width in (70, 42):
            await pilot.resize_terminal(width, 24)
            separator = columns.render_line(1).text
            content = browser.query_one("#browser-content")
            assert separator == "─" * content.content_region.width
            left = columns.content_region.x + separator.index("─")
            right = columns.content_region.x + separator.rindex("─")
            assert left - content.region.x == content.region.right - 1 - right == 2


@pytest.mark.parametrize(
    ("keys", "opens_album", "row_id", "header_id"),
    [
        (("x", "enter"), False, "search-results", "search-track-columns"),
        (("tab", "enter"), False, "list-track", "liked-columns"),
        (("tab", "end", "enter"), False, "list-recent", "recent-columns"),
        (("tab", "tab", "enter"), False, "detail-tracks", "track-columns"),
        (("tab", "down", "enter"), True, "detail-tracks", "track-columns"),
    ],
    ids=("search", "liked", "recent", "playlist", "album"),
)
async def test_track_table_contract_across_browser_views(
    keys, opens_album, row_id, header_id
) -> None:
    tracks = [
        SearchResult(
            "Same song", "Test artist", f"spotify:track:{i}", duration_ms=61000
        )
        for i in range(1, 11)
    ]

    async def fetch():
        track = Track("Same song", "Test artist", 61, tracks[1].uri)
        return PlaybackSnapshot(track, 0, False)

    async def search(query, category):
        assert (query, category) == ("x", SearchCategory.TRACK)
        return tracks

    async def saved(category, offset):
        assert offset == 0
        if category is SearchCategory.PLAYLIST:
            return LibraryPage([SearchResult("Mix", uri="spotify:playlist:mix")], None)
        if category is SearchCategory.ALBUM:
            return LibraryPage([SearchResult("Album", uri="spotify:album:album")], None)
        return LibraryPage(tracks, None)

    async def browse(uri, offset):
        assert (uri, offset) == (
            "spotify:album:album" if opens_album else "spotify:playlist:mix",
            0,
        )
        return TrackPage(
            [ContextTrack(i, item, item.duration_ms) for i, item in enumerate(tracks)],
            None,
        )

    app = SpotiApp(LivePlayback(fetch), search, browse, saved_items=saved)
    async with app.run_test(size=(90, 30)) as pilot:
        await app.workers.wait_for_complete()
        await pilot.press(*keys)
        await app.workers.wait_for_complete()
        if opens_album:
            await pilot.press("enter")
            await app.workers.wait_for_complete()

        browser = app.screen
        rows = browser.query_one(f"#{row_id}", OptionList)
        columns = browser.query_one(f"#{header_id}", Static)
        panel = browser.query_one("#browser-content")
        assert rows.has_focus
        for width in (90, 45):
            await pilot.resize_terminal(width, 32)
            header = columns.render_line(0).text
            line = columns.render_line(1).text
            assert columns.region.bottom == rows.region.y
            # Narrow tables drop the Artist column first.
            show_artist = width >= 90
            artist = ["Artist"] if show_artist else []
            assert header.split() == ["#", "Song", *artist, "Length"]
            assert line.strip() == "─" * (panel.region.width - 4)
            assert columns.content_region.x + line.index("─") == panel.region.x + 2
            assert columns.content_region.x + line.rindex("─") == panel.region.right - 3

            first = rows.render_line(0)
            playing = rows.render_line(1)
            song_column = header.index("Song")
            assert first.text[0] == ">"
            assert first.text[1:song_column].strip() == "1."
            assert playing.text[0] == " "
            # Not playing in this fixture, so the bars rest at the paused height.
            assert playing.text[1:song_column] == " " + PAUSED_EQUALIZER + " "
            assert playing.text.index("Same song") == song_column
            if show_artist:
                artist_column = header.index("Artist")
                assert playing.text[artist_column:].startswith("Test")
            assert playing.text.index("1:01") + 4 == header.index("Length") + 6
            assert any(
                segment.text.startswith("Same song")
                and segment.style.color == PLAYING_STYLE.color
                for segment in playing
            )

        await pilot.press("end")
        last = rows.render_line(9 - rows.scroll_offset.y).text
        assert last[0] == ">" and last[1:song_column].strip() == "10."
