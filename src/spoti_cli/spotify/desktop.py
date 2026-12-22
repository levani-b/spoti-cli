import asyncio
import errno
import os
import socket
import subprocess
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from time import monotonic

from .errors import RateLimited, SignInRequired, SpotifyError

DiscoverComputers = Callable[[], Awaitable[set[str]]]
DISCOVERY_DELAYS = (0.5, 1, 2, 3)
STARTUP_DISCOVERY_WINDOW = 20


@dataclass
class DesktopDiscovery:
    hostname: str
    running: bool = False
    baseline: set[str] | None = None
    launched_at: float | None = None
    device_id: str | None = None


def _spotify_running() -> bool:
    result = subprocess.run(
        ["pgrep", "-u", str(os.geteuid()), "-x", "spotify"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=2,
    )
    if result.returncode not in (0, 1):
        result.check_returncode()
    return result.returncode == 0


def _launch() -> subprocess.Popen:
    return subprocess.Popen(
        ["spotify"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


async def start_desktop(
    discover: DiscoverComputers | None,
    desktop: DesktopDiscovery | None = None,
    *,
    launch: bool = True,
) -> str | None:
    """Start the Linux desktop client and return a warning if startup fails."""
    if not sys.platform.startswith("linux"):
        return None

    with socket.socket(socket.AF_UNIX) as lock:
        # An abstract Linux socket coordinates concurrent CLI launches without a lock file.
        try:
            lock.bind(f"\0spoti-cli-spotify-start-{os.geteuid()}")
        except OSError as error:
            if error.errno == errno.EADDRINUSE:
                return None
            return "Could not coordinate Spotify desktop startup."
        try:
            if await asyncio.to_thread(_spotify_running):
                if desktop is not None:
                    desktop.running = True
                return None
        except (OSError, subprocess.SubprocessError):
            return "Could not check whether Spotify desktop is already running."
        if not launch:
            return None

        before: set[str] = set()
        discovery_warning = None
        if discover is not None:
            try:
                before = await asyncio.wait_for(discover(), timeout=2)
                if desktop is not None:
                    desktop.baseline = before
            except SignInRequired:
                discovery_warning = (
                    "Sign in with r to discover the Spotify desktop device."
                )
            except RateLimited:
                discovery_warning = (
                    "Spotify rate limited device discovery. Try again shortly."
                )
            except (SpotifyError, TimeoutError):
                pass

        try:
            # Spotify may have been started by the user during the baseline request.
            if discover is not None and await asyncio.to_thread(_spotify_running):
                if desktop is not None:
                    desktop.running = True
                    desktop.baseline = None
                return None
        except (OSError, subprocess.SubprocessError):
            return "Could not check whether Spotify desktop is already running."
        try:
            process = await asyncio.to_thread(_launch)
            if desktop is not None:
                desktop.running = True
                desktop.launched_at = monotonic()
        except FileNotFoundError:
            return (
                "Spotify desktop was not found. The spotify command must be on PATH. "
                "Set SPOTI_CLI_AUTOSTART=0 to stop starting it automatically."
            )
        except OSError:
            return "Could not launch Spotify desktop. Try opening it yourself."

        for delay in DISCOVERY_DELAYS:
            await asyncio.sleep(delay)
            if (exit_code := process.poll()) not in (None, 0):
                if desktop is not None:
                    desktop.running = False
                return f"Spotify desktop exited during startup (status {exit_code})."
            if discover is None or discovery_warning is not None:
                return discovery_warning
            try:
                devices = await asyncio.wait_for(discover(), timeout=2)
            except SignInRequired:
                return "Sign in with r to discover the Spotify desktop device."
            except RateLimited:
                return "Spotify rate limited device discovery. Try again shortly."
            except (SpotifyError, TimeoutError):
                continue
            if new_devices := devices - before:
                if (
                    desktop is not None
                    and desktop.baseline is not None
                    and len(new_devices) == 1
                ):
                    desktop.device_id = next(iter(new_devices))
                return None
        return (
            "Spotify desktop started, but its playback device is not available yet. "
            "Check that Spotify is signed in to the same account."
        )
