import asyncio
import json
from time import monotonic, time

import httpx
import pytest

from spoti_cli.playback import (
    ContextPlayback,
    LivePlayback,
    PlaybackCommand,
    PlaybackSnapshot,
    Track,
)
from spoti_cli.spotify import client as client_module
from spoti_cli.spotify.auth import SCOPE, SpotifyAuth, Tokens, TokenStore
from spoti_cli.spotify.client import SpotifyClient
from spoti_cli.spotify.desktop import DesktopDiscovery
from spoti_cli.spotify.errors import (
    PlaybackNotFound,
    RateLimited,
    SignInRequired,
    SpotifyError,
)

PLAY = "/v1/me/player/play"
DEVICES = "/v1/me/player/devices"
TRACK = "spotify:track:abc"


def no_active() -> httpx.Response:
    return httpx.Response(404, json={"error": {"reason": "NO_ACTIVE_DEVICE"}})


def computer(device_id="desktop", *, name="ubuntu", active=False, restricted=False):
    return {
        "type": "Computer",
        "name": name,
        "id": device_id,
        "is_active": active,
        "is_restricted": restricted,
    }


def listed(*devices) -> httpx.Response:
    return httpx.Response(200, json={"devices": devices})


@pytest.fixture
def client_factory(tmp_path, monkeypatch):
    monkeypatch.setattr(client_module, "RECOVERY_DELAYS", (0, 0, 0))
    store = TokenStore("client-id", tmp_path)
    store.save(Tokens("access", "refresh", time() + 3600, SCOPE))

    def make(http, desktop=None):
        return SpotifyClient(
            http,
            SpotifyAuth(http, "client-id", store),
            desktop=desktop
            if desktop is not None
            else DesktopDiscovery(
                "ubuntu", running=True, baseline=set(), launched_at=monotonic()
            ),
        )

    return make


async def test_successful_play_does_not_discover_devices(client_factory) -> None:
    calls = []

    def respond(request):
        calls.append(request.url.path)
        assert request.method == "PUT"
        assert not request.url.params
        assert json.loads(request.content) == {"uris": [TRACK]}
        return httpx.Response(204)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        await LivePlayback(send=client_factory(http).send_command).play_track(TRACK)
    assert calls == [PLAY]


@pytest.mark.parametrize(
    ("target", "body", "error"),
    [
        (TRACK, {"uris": [TRACK]}, no_active()),
        (
            ContextPlayback("spotify:album:abc", 0, TRACK),
            {"context_uri": "spotify:album:abc", "offset": {"position": 0}},
            httpx.Response(404),
        ),
        (
            ContextPlayback("spotify:playlist:abc", 12, TRACK),
            {"context_uri": "spotify:playlist:abc", "offset": {"position": 12}},
            no_active(),
        ),
    ],
)
async def test_inactive_desktop_receives_one_targeted_play(
    client_factory, target, body, error
) -> None:
    calls = []

    def respond(request):
        calls.append(request.url.path)
        if request.url.path == DEVICES:
            return listed(computer())
        assert request.url.path == PLAY
        assert request.method == "PUT"
        assert json.loads(request.content) == body
        if len(calls) == 1:
            assert not request.url.params
            return error
        assert dict(request.url.params) == {"device_id": "desktop"}
        return httpx.Response(204)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        assert await LivePlayback(send=client_factory(http).send_command).play_track(
            target
        )
    assert calls == [PLAY, DEVICES, PLAY]


async def test_late_desktop_arrival_and_duplicate_play_are_coalesced(
    client_factory,
) -> None:
    desktop = DesktopDiscovery("ubuntu")
    started = asyncio.Event()
    release = asyncio.Event()
    calls = []

    async def respond(request):
        calls.append(request.url.path)
        if request.url.path == PLAY:
            if not request.url.params:
                assert calls == [PLAY]
                return no_active()
            assert request.url.params["device_id"] == "snap"
            return httpx.Response(204)
        assert request.url.path == DEVICES
        if calls.count(DEVICES) == 1:
            started.set()
            await release.wait()
            return listed()
        return listed(computer("snap", name="Spotify Desktop"))

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        playback = LivePlayback(send=client_factory(http, desktop).send_command)
        async with asyncio.TaskGroup() as tasks:
            first = tasks.create_task(playback.play_track(TRACK))
            await asyncio.wait_for(started.wait(), timeout=1)
            duplicate = tasks.create_task(playback.play_track(TRACK))
            await asyncio.sleep(0)
            desktop.baseline = set()
            desktop.running = True
            desktop.launched_at = monotonic()
            release.set()
        assert first.result() and duplicate.result()
    assert calls == [PLAY, DEVICES, DEVICES, PLAY]


@pytest.mark.parametrize(
    ("page", "message"),
    [
        (
            listed(computer(), computer("remote", name="Phone", active=True)),
            "Another Spotify device is active",
        ),
        (
            listed(
                computer("one", name="Computer 1"), computer("two", name="Computer 2")
            ),
            "Several Spotify computers",
        ),
        (listed(computer(restricted=True)), "restricted or unavailable"),
        (
            listed({"type": "Computer", "id": "unknown"}),
            "did not confirm which devices are active",
        ),
    ],
)
async def test_unsafe_devices_are_never_targeted(client_factory, page, message) -> None:
    calls = []

    def respond(request):
        calls.append(request.url.path)
        return page if request.url.path == DEVICES else no_active()

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        playback = LivePlayback(send=client_factory(http).send_command)
        assert not await playback.play_track(TRACK)
        assert message in playback.message
    assert calls == [PLAY, DEVICES]


@pytest.mark.parametrize(
    ("status", "headers", "error"),
    [
        (403, {}, SpotifyError),
        (
            403,
            {"WWW-Authenticate": 'Bearer error="insufficient_scope"'},
            SignInRequired,
        ),
        (429, {"Retry-After": "12"}, RateLimited),
    ],
)
async def test_play_permission_and_rate_errors_do_not_discover(
    client_factory, status, headers, error
) -> None:
    calls = []

    def respond(request):
        calls.append(request.url.path)
        return httpx.Response(status, headers=headers)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        with pytest.raises(error):
            await client_factory(http).send_command(
                client_module.PlaybackCommand.PLAY, TRACK
            )
    assert calls == [PLAY]


async def test_bare_404_remains_a_404_when_device_is_active(client_factory) -> None:
    calls = []

    def respond(request):
        calls.append(request.url.path)
        if request.url.path == DEVICES:
            return listed(computer(active=True))
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        with pytest.raises(PlaybackNotFound, match="404"):
            await client_factory(http).send_command(
                client_module.PlaybackCommand.PLAY, TRACK
            )
    assert calls == [PLAY, DEVICES]


@pytest.mark.parametrize("targeted", [False, True])
async def test_timed_out_write_is_not_replayed(client_factory, targeted) -> None:
    calls = []

    def respond(request):
        calls.append(request.url.path)
        if request.url.path == DEVICES:
            return listed(computer())
        if targeted and not request.url.params:
            return no_active()
        raise httpx.ReadTimeout("timeout", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        playback = LivePlayback(send=client_factory(http).send_command)
        assert not await playback.play_track(TRACK)
        assert "Could not confirm" in playback.message
    assert calls == ([PLAY, DEVICES, PLAY] if targeted else [PLAY])


async def test_discovery_retries_temporary_failures_but_is_bounded(
    client_factory,
) -> None:
    calls = []

    def respond(request):
        calls.append(request.url.path)
        if request.url.path == DEVICES:
            raise httpx.ReadTimeout("timeout", request=request)
        return no_active()

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        playback = LivePlayback(send=client_factory(http).send_command)
        assert not await playback.play_track(TRACK)
        assert "Could not check Spotify devices in time" in playback.message
    assert calls == [PLAY, DEVICES, DEVICES, DEVICES]


async def test_rejected_targeted_play_does_not_transfer_or_retry_again(
    client_factory,
) -> None:
    calls = []

    def respond(request):
        calls.append(request.url.path)
        return listed(computer()) if request.url.path == DEVICES else no_active()

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        playback = LivePlayback(send=client_factory(http).send_command)
        assert not await playback.play_track(TRACK)
        assert "could not start playback on the Ubuntu device" in playback.message
    assert calls == [PLAY, DEVICES, PLAY]


async def test_stale_baseline_does_not_select_a_new_remote_computer(
    client_factory,
) -> None:
    desktop = DesktopDiscovery(
        "ubuntu", running=True, baseline=set(), launched_at=monotonic() - 60
    )
    calls = []

    def respond(request):
        calls.append(request.url.path)
        if request.url.path == DEVICES:
            return listed(computer("unknown", name="Remote computer"))
        return no_active()

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        playback = LivePlayback(send=client_factory(http, desktop).send_command)
        assert not await playback.play_track(TRACK)
        assert "Ubuntu Spotify device is not available" in playback.message
    assert calls == [PLAY, DEVICES, DEVICES, DEVICES]


async def test_permission_error_elsewhere_leaves_playback_working() -> None:
    playing = PlaybackSnapshot(Track("Song", "Artist", 100, TRACK), 1, True)
    paused = PlaybackSnapshot(playing.track, 1, False)
    current, signed_in, signed_out = playing, 0, False

    async def fetch():
        if signed_out:
            raise SignInRequired("Connect your Spotify account.")
        return current

    async def sign_in():
        nonlocal signed_in, signed_out
        signed_in += 1
        signed_out = False

    async def send(command, value):
        nonlocal current
        current = paused if command is PlaybackCommand.PAUSE else playing

    playback = LivePlayback(fetch, sign_in, send)
    await playback.refresh()
    playback.needs_sign_in = True  # A library or playlist request lacked permission.
    assert await playback.command(PlaybackCommand.TOGGLE)
    assert not playback.is_playing
    assert playback.needs_sign_in
    await playback.refresh(interactive=True)
    assert signed_in == 1
    assert not playback.needs_sign_in

    # Without a usable session, commands are refused and the reason stays visible.
    signed_out = True
    await playback.refresh()
    signed_out = False
    await playback.refresh()
    assert not await playback.command(PlaybackCommand.TOGGLE)
    assert playback.message == "Connect your Spotify account."
    await playback.refresh(interactive=True)
    assert signed_in == 2
    assert await playback.command(PlaybackCommand.TOGGLE)


async def test_rapid_skips_share_one_confirmation() -> None:
    tracks = [Track(f"Song {n}", "Artist", 100, f"spotify:track:{n}") for n in range(9)]
    log = []

    async def fetch():
        log.append("refresh")
        position = sum(entry == "next" for entry in log)
        return PlaybackSnapshot(tracks[position], 1, playing)

    async def send(command, value):
        nonlocal playing
        log.append(str(command))
        await asyncio.sleep(0)  # Let the other key presses arrive.
        if command in (PlaybackCommand.PLAY, PlaybackCommand.PAUSE):
            playing = command is PlaybackCommand.PLAY

    playing = True
    playback = LivePlayback(fetch, send=send)
    await playback.refresh()
    log.clear()
    assert all(
        await asyncio.gather(
            *(playback.command(PlaybackCommand.NEXT) for _ in range(5))
        )
    )
    assert log == [*["next"] * 5, "refresh"]
    assert playback.track == tracks[5]

    # Play/pause depends on the current state, so it still sees each result.
    log.clear()
    await asyncio.gather(
        playback.command(PlaybackCommand.NEXT),
        playback.command(PlaybackCommand.TOGGLE),
        playback.command(PlaybackCommand.TOGGLE),
    )
    assert log == ["next", "refresh", "pause", "refresh", "play", "refresh"]
    assert playback.is_playing


async def test_failed_skip_in_a_run_still_refreshes() -> None:
    log = []

    async def fetch():
        log.append("refresh")
        return PlaybackSnapshot(Track("Song", "Artist", 100, TRACK), 1, True)

    async def send(command, value):
        log.append(str(command))
        await asyncio.sleep(0)
        if log.count("next") == 2:
            raise SpotifyError("Spotify does not allow that action.")

    playback = LivePlayback(fetch, send=send)
    await playback.refresh()
    log.clear()
    results = await asyncio.gather(
        *(playback.command(PlaybackCommand.NEXT) for _ in range(2))
    )
    assert results == [True, False]
    assert "does not allow" in playback.message
    await playback.command(PlaybackCommand.TOGGLE)
    assert log[:4] == ["next", "next", "refresh", "pause"]
