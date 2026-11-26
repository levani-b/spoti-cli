import asyncio
from time import time

import httpx
import pytest
from rich.cells import cell_len
from textual.widgets import OptionList, Static

from spoti_cli.app import SpotiApp
from spoti_cli.playback import LivePlayback, PlaybackSnapshot, Track
from spoti_cli.screens.track_list import PLAYING_STYLE, TrackList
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
            and segment.style.bgcolor.name == "#303245"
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
        assert len(frame) == 3 and frame.strip()
        await pilot.pause(0.3)
        assert bars(1) != frame
        marker_center = header.index("#")
        assert rows.render_line(1).text[marker_center - 1 : marker_center + 2] == bars(
            1
        )
        assert rows.render_line(1).text[5] == " "
        selection_style = next(iter(rows.render_line(0))).style
        await pilot.press("down")
        assert rows.render_line(1).text.startswith(">")
        assert rows.render_line(1).text[1:6] == bars(1).center(4) + " "
        assert next(iter(rows.render_line(1))).style.color == selection_style.color
        assert title_style(1).bgcolor == selection_style.bgcolor
        assert title_style(1).color == PLAYING_STYLE.color
        assert bars(1).strip()

        await pilot.press("ctrl+g")
        hidden = bars(1)
        await pilot.pause(0.3)
        assert bars(1) == hidden
        await pilot.press("ctrl+g")
        assert app.screen is browser and rows.highlighted == 1

        playing = False
        await pilot.press("r")
        await app.workers.wait_for_complete()
        paused = bars(1)
        await pilot.pause(0.3)
        assert bars(1) == paused and paused.strip()
        assert title_style(1).color == PLAYING_STYLE.color

        track_id = "first"
        await pilot.press("r")
        await app.workers.wait_for_complete()
        assert len(bars(0)) == 3 and bars(1) == "2."
        assert title_style(0).color == PLAYING_STYLE.color
        assert title_style(1).color != PLAYING_STYLE.color
        assert rows.highlighted == 1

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
            assert separator == " " + "─" * (content.content_region.width - 2) + " "
            left = columns.content_region.x + separator.index("─")
            right = columns.content_region.x + separator.rindex("─")
            assert left - content.region.x == content.region.right - 1 - right == 2
