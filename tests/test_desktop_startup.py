import asyncio
import os
import subprocess
from time import time
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from spoti_cli.app import SpotiApp
from spoti_cli.playback import LivePlayback
from spoti_cli.screens.browser import Browser
from spoti_cli.spotify import desktop
from spoti_cli.spotify.auth import SCOPE, SpotifyAuth, Tokens, TokenStore
from spoti_cli.spotify.client import SpotifyClient
from spoti_cli.spotify.errors import RateLimited, SignInRequired, SpotifyError


@pytest.fixture
def commands(monkeypatch):
    monkeypatch.setattr(desktop, "DISCOVERY_DELAYS", (0, 0, 0))
    check = Mock(return_value=subprocess.CompletedProcess([], 1))
    process = Mock()
    process.poll.return_value = None
    launch = Mock(return_value=process)
    monkeypatch.setattr(desktop.subprocess, "run", check)
    monkeypatch.setattr(desktop.subprocess, "Popen", launch)
    return check, launch, process


async def test_existing_spotify_process_is_not_launched(commands) -> None:
    check, launch, _ = commands
    check.return_value = subprocess.CompletedProcess([], 0)
    discover = AsyncMock()
    assert await desktop.start_desktop(discover) is None
    assert check.call_args.args[0] == [
        "pgrep",
        "-u",
        str(os.geteuid()),
        "-x",
        "spotify",
    ]
    launch.assert_not_called()
    discover.assert_not_awaited()


async def test_startup_waits_for_new_computer_and_suppresses_output(commands) -> None:
    check, launch, _ = commands
    discover = AsyncMock(
        side_effect=[
            {"remote"},
            SpotifyError("temporary failure"),
            {"remote"},
            {"remote", "desktop"},
        ]
    )
    evidence = desktop.DesktopDiscovery("ubuntu")
    assert await desktop.start_desktop(discover, evidence) is None
    assert evidence.running and evidence.launched_at is not None
    assert evidence.baseline == {"remote"} and evidence.device_id == "desktop"
    assert check.call_count == 2
    launch.assert_called_once_with(
        ["spotify"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    assert discover.await_count == 4


@pytest.mark.parametrize(
    ("failure", "message"),
    [(FileNotFoundError(), "not found"), (PermissionError(), "Could not launch")],
)
async def test_missing_executable_and_spawn_failure(commands, failure, message) -> None:
    _, launch, _ = commands
    launch.side_effect = failure
    assert message in await desktop.start_desktop(None)


@pytest.mark.parametrize("running", [False, True])
async def test_autostart_can_be_turned_off(commands, running) -> None:
    check, launch, _ = commands
    check.return_value = subprocess.CompletedProcess([], 0 if running else 1)
    discover = AsyncMock()
    evidence = desktop.DesktopDiscovery("linux")
    assert await desktop.start_desktop(discover, evidence, launch=False) is None
    # Knowing that Spotify runs here still helps playback find this computer.
    assert evidence.running is running
    launch.assert_not_called()
    discover.assert_not_awaited()


async def test_early_process_exit(commands) -> None:
    _, _, process = commands
    process.poll.return_value = 1
    discover = AsyncMock(return_value=set())
    assert "exited during startup (status 1)" in await desktop.start_desktop(discover)
    assert discover.await_count == 1


async def test_discovery_timeout_ignores_existing_computers(commands) -> None:
    _, launch, _ = commands
    discover = AsyncMock(return_value={"remote"})
    assert "device is not available yet" in await desktop.start_desktop(discover)
    launch.assert_called_once()
    assert discover.await_count == 4


@pytest.mark.parametrize(
    ("error", "message"),
    [(SignInRequired("expired"), "Sign in with r"), (RateLimited(30), "rate limited")],
)
async def test_discovery_stops_for_authentication_and_rate_limits(
    commands, error, message
) -> None:
    _, launch, _ = commands
    discover = AsyncMock(side_effect=error)
    assert message in await desktop.start_desktop(discover)
    launch.assert_called_once()
    discover.assert_awaited_once()


async def test_concurrent_startup_only_launches_once(commands) -> None:
    _, launch, _ = commands
    started = asyncio.Event()
    release = asyncio.Event()

    async def discover():
        if not started.is_set():
            started.set()
            await release.wait()
            return set()
        return {"desktop"}

    async with asyncio.TaskGroup() as tasks:
        first = tasks.create_task(desktop.start_desktop(discover))
        await asyncio.wait_for(started.wait(), timeout=1)
        assert await desktop.start_desktop(discover) is None
        release.set()
    assert first.result() is None
    launch.assert_called_once()


async def test_device_discovery_is_read_only(tmp_path) -> None:
    store = TokenStore("client-id", tmp_path)
    store.save(Tokens("access", "refresh", time() + 3600, SCOPE))

    def respond(request):
        assert request.method == "GET"
        assert request.url.path == "/v1/me/player/devices"
        assert request.headers["Authorization"] == "Bearer access"
        return httpx.Response(
            200,
            json={
                "devices": [
                    {"type": "Speaker", "id": "remote", "is_active": True},
                    {"type": "Computer", "id": "desktop", "is_active": False},
                    {"type": "Computer", "id": "blocked", "is_restricted": True},
                    {"type": "Computer", "id": None},
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        client = SpotifyClient(http, SpotifyAuth(http, "client-id", store))
        assert await client.get_computer_device_ids() == {"desktop"}


async def test_textual_navigation_works_while_startup_waits(monkeypatch) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()

    async def startup():
        entered.set()
        await release.wait()
        return "Startup test warning."

    app = SpotiApp(LivePlayback(), desktop_startup=startup)
    notice = Mock()
    monkeypatch.setattr(app, "notify", notice)
    async with app.run_test() as pilot:
        await asyncio.wait_for(entered.wait(), timeout=1)
        await pilot.pause()
        assert isinstance(app.screen, Browser)
        release.set()
        await app.workers.wait_for_complete()
    notice.assert_called_once_with(
        "Startup test warning.", title="Spotify desktop", severity="warning"
    )
