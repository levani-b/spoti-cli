import asyncio
from io import BytesIO

import httpx
import pytest
from PIL import Image
from textual.widgets import ProgressBar, Static

from spoti_cli.app import SpotiApp
from spoti_cli.playback import FakePlayback, LivePlayback, PlaybackSnapshot, Track
from spoti_cli.screens.mini_player import progress_sample
from spoti_cli.widgets.artwork import AlbumArtwork, _cover, _placeholder


async def test_now_playing_layout_adapts_to_terminal_size() -> None:
    app = SpotiApp()

    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        screen = app.screen
        player = screen.query_one("#player")
        artwork = screen.query_one("#artwork")
        pixels = artwork.query_one(AlbumArtwork)
        track_info = screen.query_one("#track-info")
        shortcuts = screen.query_one("#shortcuts", Static)

        assert player.border_title == "spoti-cli"
        assert not screen.query("#header")
        assert not artwork.query("#artwork-label")
        # Fake playback only toggles, so only the keys it accepts are listed.
        full_footer = "p play/pause · ? help · q quit"
        assert str(shortcuts.render()) == full_footer
        assert shortcuts.size.height == 1
        assert shortcuts.styles.text_align == "center"
        assert player.styles.border_top[0] == "round"
        for section in (artwork, track_info):
            assert section.styles.border_bottom[0] == ""
        assert player.region.x - screen.region.x == pytest.approx(
            screen.region.right - player.region.right, abs=1
        )
        assert artwork.region.bottom <= track_info.region.y
        assert track_info.region.bottom <= player.region.bottom
        assert player.region.bottom <= shortcuts.region.y
        assert pixels.display
        original = str(pixels.render())
        assert "▀" in original
        assert len(original.splitlines()) == 6
        assert pixels.size.height == 13
        assert pixels.styles.content_align_horizontal == "center"
        assert pixels.styles.text_align == "center"
        assert player.region.width < screen.size.width

        await pilot.resize_terminal(30, 14)
        await pilot.pause()
        assert pixels.display
        assert pixels.size.height == 3
        assert shortcuts.size.height == 1
        assert str(shortcuts.render()) == "p play/pause · ? help"
        assert player.region.width <= screen.size.width

        await pilot.resize_terminal(10, 24)
        assert pixels.display
        narrow_lines = str(pixels.render()).splitlines()
        assert narrow_lines
        assert max(map(len, narrow_lines)) <= pixels.size.width
        assert len(narrow_lines) < len(original.splitlines())
        await pilot.pause()
        footer = str(shortcuts.render())
        assert shortcuts.size.height == 1
        assert "\n" not in footer and len(footer) <= shortcuts.content_size.width

        await pilot.resize_terminal(80, 24)
        await pilot.pause()
        assert pixels.display
        assert str(pixels.render()) == original
        assert str(shortcuts.render()) == full_footer


def test_placeholder_cache_reuses_rendering_at_the_same_width() -> None:
    assert _placeholder(12) is _placeholder(12)
    assert _placeholder(8) is not _placeholder(12)


def test_cover_preserves_non_square_aspect_ratios() -> None:
    rgb = bytes((25, 50, 100)) * (28 * 14)
    assert _cover((28, 14), rgb, 28).plain.splitlines() == ["▀" * 28] * 7
    assert _cover((14, 28), rgb, 28).plain.splitlines() == ["▀" * 14] * 14


def test_progress_samples_half_seconds_and_keeps_exact_end() -> None:
    assert progress_sample(0.49, 120) == 0
    assert progress_sample(0.5, 120) == 0.5
    assert progress_sample(0.99, 120) == 0.5
    assert progress_sample(1, 120) == 1
    assert progress_sample(120.2, 120.2) == 120.2


async def test_now_playing_keyboard_controls() -> None:
    now = 100.0
    playback = FakePlayback(clock=lambda: now)
    app = SpotiApp(playback)

    async with app.run_test(size=(36, 24)) as pilot:
        title = app.screen.query_one("#track-title", Static)
        artist = app.screen.query_one("#track-artist", Static)
        status = app.screen.query_one("#playback-status", Static)
        elapsed = app.screen.query_one("#playback-elapsed", Static)
        duration = app.screen.query_one("#playback-duration", Static)

        def time_label() -> str:
            return f"{elapsed.render()} / {duration.render()}"

        progress = app.screen.query_one("#progress", ProgressBar)
        assert str(title.render()) == "Midnight Relay"
        assert str(artist.render()) == "Signal Archive"
        assert "Paused" in str(status.render())
        assert time_label() == "0:00 / 3:44"

        artwork = app.screen.query_one(AlbumArtwork)
        initial_artwork = artwork.render()
        await pilot.press("p")
        assert artwork.render() is initial_artwork
        assert "Playing" in str(status.render())
        now += 0.5
        await pilot.pause(0.55)
        assert progress.progress == 0.5
        assert time_label() == "0:00 / 3:44"
        now += 4.5
        await pilot.press("p")
        assert "Paused" in str(status.render())
        assert progress.progress == 5
        assert time_label() == "0:05 / 3:44"
        now += 10
        await pilot.pause(0.55)
        assert progress.progress == 5

        await pilot.press("q")
        assert app.return_code == 0


async def test_progress_reconciles_seek_and_track_change() -> None:
    track = Track("First", "Artist", 120)
    snapshot = PlaybackSnapshot(track, 60, False)

    async def fetch():
        return snapshot

    app = SpotiApp(LivePlayback(fetch))
    async with app.run_test() as pilot:
        await pilot.press("ctrl+g")
        await app.workers.wait_for_complete()
        progress = app.screen.query_one("#progress", ProgressBar)
        assert progress.progress == 60

        snapshot = PlaybackSnapshot(track, 0, False)
        await pilot.press("r")
        await app.workers.wait_for_complete()
        assert progress.progress == 0

        snapshot = PlaybackSnapshot(Track("Second", "Artist", 150), 2.5, False)
        await pilot.press("r")
        await app.workers.wait_for_complete()
        assert progress.total == 150
        assert progress.progress == 2.5


async def test_next_track_appears_when_the_current_one_ends() -> None:
    first = Track("First", "Artist", 100, "spotify:track:first")
    replies = [
        PlaybackSnapshot(first, 99.7, True),
        PlaybackSnapshot(first, 100, True),  # Spotify has not caught up yet.
        PlaybackSnapshot(
            Track("Second", "Artist", 100, "spotify:track:second"), 0, True
        ),
    ]
    reads = 0

    async def fetch():
        nonlocal reads
        reads += 1
        return replies[min(reads, len(replies)) - 1]

    app = SpotiApp(LivePlayback(fetch))
    async with app.run_test():
        # Regular polling only runs every five seconds.
        async with asyncio.timeout(4):
            while app.playback.track is None or app.playback.track.title != "Second":
                await asyncio.sleep(0.05)
        await asyncio.sleep(0.7)
    assert reads == 3


async def test_track_stuck_at_its_end_is_not_polled_forever() -> None:
    reads = 0

    async def fetch():
        nonlocal reads
        reads += 1
        return PlaybackSnapshot(Track("Track", "Artist", 100), 100, True)

    app = SpotiApp(LivePlayback(fetch))
    async with app.run_test():
        await asyncio.sleep(3)
    assert reads == 4


@pytest.mark.parametrize("recovers", [True, False])
async def test_failed_artwork_download_is_retried(recovers) -> None:
    image = BytesIO()
    Image.new("RGB", (8, 8), "red").save(image, format="PNG")
    downloads = 0

    async def fetch():
        track = Track("Track", "Artist", 100, artwork_url="https://i.scdn.co/cover")
        return PlaybackSnapshot(track, 1, False)

    def respond(request):
        nonlocal downloads
        downloads += 1
        if downloads == 1 or not recovers:
            raise httpx.ConnectError("offline", request=request)
        return httpx.Response(200, content=image.getvalue())

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        app = SpotiApp(LivePlayback(fetch), artwork_http=http)
        async with app.run_test() as pilot:
            await app.workers.wait_for_complete()
            await pilot.press("ctrl+g")
            for _ in range(4):
                await pilot.press("r")
                await app.workers.wait_for_complete()
                await pilot.pause()
            artwork = app.screen.query_one(AlbumArtwork)
            assert ("https://i.scdn.co/cover" in artwork._images) is recovers
    assert downloads == (2 if recovers else 3)
