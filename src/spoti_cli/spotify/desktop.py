import asyncio
import errno
import os
import socket
import subprocess
import sys
from collections.abc import Awaitable, Callable

from .errors import RateLimited, SignInRequired, SpotifyError

DiscoverComputers = Callable[[], Awaitable[set[str]]]
DISCOVERY_DELAYS = (0.5, 1, 2, 3)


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


async def start_desktop(discover: DiscoverComputers | None) -> str | None:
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
                return None
        except (OSError, subprocess.SubprocessError):
            return "Could not check whether Spotify desktop is already running."

        before: set[str] = set()
        discovery_warning = None
        if discover is not None:
            try:
                before = await asyncio.wait_for(discover(), timeout=2)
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
                return None
        except (OSError, subprocess.SubprocessError):
            return "Could not check whether Spotify desktop is already running."
        try:
            process = await asyncio.to_thread(_launch)
        except FileNotFoundError:
            return "Spotify desktop was not found. The spotify command must be on PATH."
        except OSError:
            return "Could not launch Spotify desktop. Try opening it from Ubuntu."

        for delay in DISCOVERY_DELAYS:
            await asyncio.sleep(delay)
            if (exit_code := process.poll()) not in (None, 0):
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
            if devices - before:
                return None
        return (
            "Spotify desktop started, but its playback device is not available yet. "
            "Check that Spotify is signed in to the same account."
        )
