import asyncio
import base64
import hashlib
from io import BytesIO
from time import time
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from PIL import Image
from rich.color import Color
from textual.widgets import ProgressBar, Static

from spoti_cli import playback as playback_module
from spoti_cli.app import SpotiApp
from spoti_cli.playback import LivePlayback, PlaybackCommand
from spoti_cli.screens.shortcut_help import ShortcutHelp
from spoti_cli.screens.sign_in import SignIn
from spoti_cli.spotify import auth as auth_module
from spoti_cli.spotify.auth import REDIRECT_URI, SCOPE, SpotifyAuth, Tokens, TokenStore
from spoti_cli.spotify.client import PLAYER_URL, SpotifyClient
from spoti_cli.spotify.errors import RateLimited, SignInRequired, SpotifyError
from spoti_cli.theme import TEXT_MUTED
from spoti_cli.widgets.artwork import AlbumArtwork


async def test_loopback_ignores_invalid_path_and_state(monkeypatch) -> None:
    start_server = asyncio.start_server
    address = ""

    async def ephemeral_server(handler, host, port):
        nonlocal address
        assert host == "127.0.0.1"
        server = await start_server(handler, host, 0)
        address = f"http://{host}:{server.sockets[0].getsockname()[1]}"
        return server

    def open_browser(_):
        with httpx.Client(base_url=address, timeout=5, trust_env=False) as browser:
            assert browser.get("/wrong?state=expected&code=wrong").status_code == 400
            assert browser.get("/callback?state=wrong&code=wrong").status_code == 400
            assert (
                browser.get("/callback?state=expected&state=&code=wrong").status_code
                == 400
            )
            assert (
                browser.get("/callback?state=expected&code=approved").status_code == 200
            )
        return True

    monkeypatch.setattr(auth_module.asyncio, "start_server", ephemeral_server)
    monkeypatch.setattr(auth_module.webbrowser, "open", open_browser)
    monkeypatch.setenv("BROWSER", "test")
    assert await auth_module.receive_code(
        "https://accounts.spotify.com/authorize", "expected"
    ) == ("approved")


async def test_pkce_sign_in_and_refresh(tmp_path, monkeypatch) -> None:
    authorization = {}

    async def callback(url, state):
        authorization.update(parse_qs(urlsplit(url).query))
        assert authorization["state"] == [state]
        assert authorization["redirect_uri"] == [REDIRECT_URI]
        assert authorization["scope"] == [
            "user-read-playback-state user-modify-playback-state playlist-read-private "
            "user-library-read user-library-modify playlist-read-collaborative user-read-recently-played "
            "playlist-modify-public playlist-modify-private"
        ]
        return "code"

    monkeypatch.setattr(auth_module, "receive_code", callback)
    store = TokenStore("client-id", tmp_path / "tokens")

    def respond(request):
        form = parse_qs(request.content.decode())
        assert request.url.path == "/api/token"
        assert form["client_id"] == ["client-id"]
        assert "client_secret" not in form
        if form["grant_type"] == ["authorization_code"]:
            verifier = form["code_verifier"][0]
            challenge = (
                base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
                .decode()
                .rstrip("=")
            )
            assert authorization["code_challenge"] == [challenge]
            assert authorization["code_challenge_method"] == ["S256"]
            assert form["code"] == ["code"]
            return httpx.Response(
                200,
                json={
                    "access_token": "first",
                    "refresh_token": "saved",
                    "expires_in": 3600,
                },
            )
        assert form["refresh_token"] == ["saved"]
        return httpx.Response(200, json={"access_token": "new", "expires_in": 3600})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        await SpotifyAuth(http, "client-id", store).sign_in()
        assert store.load().access_token == "first"
        store.save(Tokens("first", "saved", time() - 1))
        assert await SpotifyAuth(http, "client-id", store).access_token() == "new"
        assert store.load().refresh_token == "saved"
        assert store.path.stat().st_mode & 0o077 == 0


async def test_invalid_refresh_token_requires_sign_in(tmp_path) -> None:
    store = TokenStore("client-id", tmp_path / "tokens")
    store.save(Tokens("expired", "expired-refresh", time() - 1))
    transport = httpx.MockTransport(
        lambda _: httpx.Response(400, json={"error": "invalid_grant"})
    )
    async with httpx.AsyncClient(transport=transport) as http:
        with pytest.raises(SignInRequired):
            await SpotifyAuth(http, "client-id", store).access_token()
    assert store.load() is None


def rotating_accounts(started=None, release=None):
    """Replace the refresh token on every use and reject the previous one."""
    valid, count = "refresh-0", 0

    async def respond(request):
        nonlocal valid, count
        if parse_qs(request.content.decode())["refresh_token"] != [valid]:
            return httpx.Response(400, json={"error": "invalid_grant"})
        count += 1
        valid = f"refresh-{count}"
        body = {
            "access_token": f"access-{count}",
            "refresh_token": valid,
            "expires_in": 3600,
        }
        if started is not None:
            started.set()
            await release.wait()
        return httpx.Response(200, json=body)

    return httpx.AsyncClient(transport=httpx.MockTransport(respond))


@pytest.mark.parametrize(
    ("response", "kind", "message"),
    [
        (httpx.Response(503, text="<html>"), SpotifyError, "temporarily unavailable"),
        (httpx.Response(429, headers={"Retry-After": "7"}), RateLimited, "rate limit"),
        (
            httpx.Response(400, json={"error": "invalid_client"}),
            SpotifyError,
            "Check your app settings",
        ),
    ],
)
async def test_accounts_failures_keep_tokens(tmp_path, response, kind, message) -> None:
    store = TokenStore("client-id", tmp_path / "tokens")
    store.save(Tokens("expired", "refresh", time() - 1))
    transport = httpx.MockTransport(lambda _: response)
    async with httpx.AsyncClient(transport=transport) as http:
        with pytest.raises(kind, match=message) as error:
            await SpotifyAuth(http, "client-id", store).access_token()
    if kind is RateLimited:
        assert error.value.retry_after == 7
    assert store.load().refresh_token == "refresh"


@pytest.mark.parametrize("start", ["player", "browser"])
@pytest.mark.parametrize("cancel", [False, True])
async def test_sign_in_shows_link_and_can_be_cancelled(
    tmp_path, monkeypatch, start, cancel
) -> None:
    approved = asyncio.Event()
    links = []

    async def callback(url, state):
        links.append(url)
        await approved.wait()
        return "code"

    def respond(request):
        if request.url.host == "accounts.spotify.com":
            return httpx.Response(
                200,
                json={"access_token": "a", "refresh_token": "r", "expires_in": 3600},
            )
        return player_response()

    monkeypatch.setattr(auth_module, "receive_code", callback)
    store = TokenStore("client-id", tmp_path / "tokens")
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        auth = SpotifyAuth(http, "client-id", store)
        client = SpotifyClient(http, auth)
        app = SpotiApp(LivePlayback(client.get_playback, auth.sign_in))
        auth.show_link = app.show_sign_in_link
        async with app.run_test(size=(60, 24)) as pilot:
            await app.workers.wait_for_complete()
            await pilot.press("ctrl+g" if start == "player" else "tab")
            origin, focused = app.screen, app.screen.focused
            await pilot.press("r")
            await pilot.pause()
            dialog = app.screen
            assert isinstance(dialog, SignIn)
            link = dialog.query_one("#sign-in-link", Static)
            assert str(link.render()) == links[0]
            assert dialog.query_one("#sign-in-dialog").region.width <= 60
            await pilot.press("c")
            assert app.clipboard == links[0]
            if cancel:
                await pilot.press("escape")
            else:
                approved.set()
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert app.screen is origin and origin.focused is focused
            if cancel:
                assert "cancelled" in app.playback.message
                assert app.playback.needs_sign_in
                await pilot.press("r")  # Signing in again still works.
                await pilot.pause()
                assert isinstance(app.screen, SignIn)
                approved.set()
                await app.workers.wait_for_complete()
            assert app.playback.track.title == "Track"
            assert not app.playback.needs_sign_in


async def test_second_copy_uses_tokens_saved_by_the_first(tmp_path) -> None:
    store = TokenStore("client-id", tmp_path / "tokens")
    store.save(Tokens("access-0", "refresh-0", time() + 3000))
    async with rotating_accounts() as http:
        first, second = (SpotifyAuth(http, "client-id", store) for _ in range(2))
        assert await first.access_token() == await second.access_token() == "access-0"
        assert await first.access_token(rejected="access-0") == "access-1"
        assert await second.access_token(rejected="access-0") == "access-1"
        assert await second.access_token(rejected="access-1") == "access-2"
    assert store.load().refresh_token == "refresh-2"


async def test_rejected_refresh_keeps_tokens_saved_meanwhile(tmp_path) -> None:
    store = TokenStore("client-id", tmp_path / "tokens")
    store.save(Tokens("old", "old-refresh", time() - 1))

    def respond(_):
        # Another copy saves its tokens while this request is on its way.
        store.save(Tokens("other", "other-refresh", time() + 3600))
        return httpx.Response(400, json={"error": "invalid_grant"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        assert await SpotifyAuth(http, "client-id", store).access_token() == "other"
    assert store.load().refresh_token == "other-refresh"


async def test_cancelled_refresh_still_saves_new_tokens(tmp_path) -> None:
    store = TokenStore("client-id", tmp_path / "tokens")
    store.save(Tokens("access-0", "refresh-0", time() - 1))
    started, release = asyncio.Event(), asyncio.Event()
    async with rotating_accounts(started, release) as http:
        auth = SpotifyAuth(http, "client-id", store)
        caller = asyncio.create_task(auth.access_token())
        await started.wait()
        caller.cancel()
        with pytest.raises(asyncio.CancelledError):
            await caller
        following = asyncio.create_task(auth.access_token())
        await asyncio.sleep(0)
        release.set()
        assert await following == "access-1"
    assert store.load().refresh_token == "refresh-1"


async def test_failed_save_keeps_new_tokens_in_memory(tmp_path, monkeypatch) -> None:
    store = TokenStore("client-id", tmp_path / "tokens")
    store.save(Tokens("access-0", "refresh-0", time() - 1))

    def fail(_):
        raise SpotifyError("Cannot save the private Spotify token store.")

    async with rotating_accounts() as http:
        auth = SpotifyAuth(http, "client-id", store)
        with monkeypatch.context() as patch:
            patch.setattr(store, "save", fail)
            with pytest.raises(SpotifyError, match="Cannot save"):
                await auth.access_token()
        assert await auth.access_token() == "access-1"
        assert await auth.access_token(rejected="access-1") == "access-2"
    assert store.load().refresh_token == "refresh-2"


async def test_live_screen_renders_mocked_playback_and_errors(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(playback_module, "monotonic", lambda: 100.0)
    store = TokenStore("client-id", tmp_path / "tokens")
    store.save(Tokens("expired-server-side", "saved", time() + 3600))
    replies = iter([401, 200, "offline", 204])

    def respond(request):
        if request.url.host == "accounts.spotify.com":
            return httpx.Response(
                200, json={"access_token": "live", "expires_in": 3600}
            )
        assert request.url == PLAYER_URL
        assert request.method == "GET"
        reply = next(replies)
        expected = "expired-server-side" if reply == 401 else "live"
        assert request.headers["Authorization"] == f"Bearer {expected}"
        if reply == "offline":
            raise httpx.ConnectError("offline", request=request)
        if reply != 200:
            return httpx.Response(reply)
        return httpx.Response(
            200,
            json={
                "item": {
                    "name": "[Real Track]",
                    "artists": [{"name": "First Artist"}, {"name": "Second Artist"}],
                    "duration_ms": 185000,
                },
                "progress_ms": 42000,
                "is_playing": True,
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        auth = SpotifyAuth(http, "client-id", store)
        client = SpotifyClient(http, auth)
        app = SpotiApp(LivePlayback(client.get_playback, auth.sign_in))
        async with app.run_test() as pilot:
            await app.workers.wait_for_complete()
            await pilot.press("ctrl+g")
            title = app.screen.query_one("#track-title", Static)
            artist = app.screen.query_one("#track-artist", Static)
            status = app.screen.query_one("#playback-status", Static)
            bar = app.screen.query_one("#progress", ProgressBar)
            assert str(title.render()) == "[Real Track]"
            assert str(artist.render()) == "First Artist, Second Artist"
            assert "Playing" in str(status.render())
            assert bar.total == 185
            assert bar.progress == 42

            await pilot.press("p", "r")
            await app.workers.wait_for_complete()
            assert "last known" in str(status.render())
            assert "Cannot reach Spotify" in str(status.render())
            assert str(title.render()) == "[Real Track]"

            await pilot.press("r")
            await app.workers.wait_for_complete()
            assert str(status.render()) == "No active playback"
            assert str(title.render()) == ""
            assert bar.progress == 0


async def test_retry_after_is_preserved(tmp_path) -> None:
    store = TokenStore("client-id", tmp_path / "tokens")
    store.save(Tokens("valid", "saved", time() + 3600))
    transport = httpx.MockTransport(
        lambda _: httpx.Response(429, headers={"Retry-After": "45"})
    )
    async with httpx.AsyncClient(transport=transport) as http:
        client = SpotifyClient(http, SpotifyAuth(http, "client-id", store))
        with pytest.raises(RateLimited) as error:
            await client.get_playback()
    assert error.value.retry_after == 45


def mode_icons(modes):
    """The shuffle and repeat icons, each with whether it shows as on (not muted)."""
    muted = Color.parse(TEXT_MUTED)
    return [
        (segment.text.strip(), segment.style.color != muted)
        for segment in modes.render_line(0)
        if segment.text.strip()
    ]


def player_response(title="Track", playing=True, position_ms=42000, **extra):
    return httpx.Response(
        200,
        json={
            "item": {"name": title, "duration_ms": 180000},
            "is_playing": playing,
            "progress_ms": position_ms,
            **extra,
        },
    )


async def test_live_keyboard_playback_controls(tmp_path) -> None:
    store = TokenStore("client-id", tmp_path)
    store.save(Tokens("access", "refresh", time() + 3600, SCOPE))
    responses = iter(
        [
            ("GET", "", player_response()),
            ("PUT", "/pause", httpx.Response(204)),
            ("GET", "", player_response(playing=False)),
            ("PUT", "/play", httpx.Response(204)),
            ("GET", "", player_response()),
            ("POST", "/next", httpx.Response(204)),
            ("GET", "", player_response("Next", position_ms=0)),
            ("POST", "/previous", httpx.Response(204)),
            ("GET", "", player_response(position_ms=25000)),
            ("PUT", "/seek", httpx.Response(204)),
            ("GET", "", player_response(position_ms=25000)),
            ("GET", "", player_response(position_ms=0)),
        ]
    )

    def respond(request):
        method, path, response = next(responses)
        assert request.method == method
        assert str(request.url).split("?")[0] == PLAYER_URL + path
        assert dict(request.url.params) == (
            {"position_ms": "0"} if path == "/seek" else {}
        )
        return response

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        auth = SpotifyAuth(http, "client-id", store)
        client = SpotifyClient(http, auth)
        app = SpotiApp(
            LivePlayback(client.get_playback, auth.sign_in, client.send_command)
        )
        async with app.run_test() as pilot:
            await app.workers.wait_for_complete()
            await pilot.press("ctrl+g")
            status = app.screen.query_one("#playback-status", Static)
            track = app.screen.query_one("#track-title", Static)
            bar = app.screen.query_one("#progress", ProgressBar)
            for key, title, state, position in (
                ("p", "Track", "Paused", 42),
                ("p", "Track", "Playing", 42),
                ("n", "Next", "Playing", 0),
                ("b", "Track", "Playing", 25),
                ("s", "Track", "Playing", 0),
            ):
                await pilot.press(key)
                await app.workers.wait_for_complete()
                assert str(track.render()) == title
                assert state in str(status.render())
                assert bar.progress == position
            await pilot.press("q")
            assert app.return_code == 0
    assert next(responses, None) is None


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (
            httpx.Response(404, json={"error": {"reason": "NO_ACTIVE_DEVICE"}}),
            "No active Spotify device",
        ),
        (
            httpx.Response(403, json={"error": {"reason": "RESTRICTION_VIOLATED"}}),
            "does not allow",
        ),
        (httpx.Response(500), "could not confirm"),
    ],
)
async def test_playback_command_errors(tmp_path, response, message) -> None:
    store = TokenStore("client-id", tmp_path)
    store.save(Tokens("access", "refresh", time() + 3600, SCOPE))
    methods = []

    def respond(request):
        methods.append(request.method)
        return player_response() if request.method == "GET" else response

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        client = SpotifyClient(http, SpotifyAuth(http, "client-id", store))
        playback = LivePlayback(client.get_playback, send=client.send_command)
        await playback.refresh()
        await playback.command(PlaybackCommand.NEXT)
        assert message in playback.message
        assert playback.track.title == "Track"
        assert methods == ["GET", "POST"]
        if response.status_code == 500:
            await playback.command(PlaybackCommand.NEXT)
            assert methods == ["GET", "POST", "GET", "POST"]


async def test_rapid_toggles_wait_for_reconciliation(tmp_path) -> None:
    store = TokenStore("client-id", tmp_path)
    store.save(Tokens("access", "refresh", time() + 3600, SCOPE))
    paused = asyncio.Event()
    release = asyncio.Event()
    playing = True
    requests = []

    async def respond(request):
        nonlocal playing
        path = request.url.path.removeprefix("/v1/me/player")
        requests.append(path)
        if path == "/pause":
            paused.set()
            await release.wait()
            playing = False
        elif path == "/play":
            playing = True
        else:
            return player_response(playing=playing)
        return httpx.Response(204)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        client = SpotifyClient(http, SpotifyAuth(http, "client-id", store))
        playback = LivePlayback(client.get_playback, send=client.send_command)
        await playback.refresh()
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(playback.command(PlaybackCommand.TOGGLE))
            await asyncio.wait_for(paused.wait(), timeout=1)
            tasks.create_task(playback.command(PlaybackCommand.TOGGLE))
            await playback.refresh()
            await asyncio.sleep(0)
            assert requests == ["", "/pause"]
            release.set()
        assert requests == ["", "/pause", "", "/play", ""]
        assert playback.is_playing


async def test_read_only_session_can_request_control_scope(tmp_path) -> None:
    store = TokenStore("client-id", tmp_path)
    store.save(Tokens("read-only", "refresh", time() + 3600))

    def respond(request):
        assert request.method == "GET"
        return player_response()

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        client = SpotifyClient(http, SpotifyAuth(http, "client-id", store))
        playback = LivePlayback(client.get_playback, send=client.send_command)
        await playback.refresh()
        await playback.command(PlaybackCommand.TOGGLE)
        assert playback.needs_sign_in
        assert "Press r to authorize playback controls" in playback.message
        assert playback.track.title == "Track"


async def test_command_refreshes_a_rejected_access_token_once(tmp_path) -> None:
    store = TokenStore("client-id", tmp_path)
    store.save(Tokens("old", "refresh", time() + 3600, SCOPE))
    requests = []

    def respond(request):
        requests.append(request.url.path)
        if request.url.host == "accounts.spotify.com":
            return httpx.Response(200, json={"access_token": "new", "expires_in": 3600})
        assert request.method == "POST"
        if len(requests) == 1:
            assert request.headers["Authorization"] == "Bearer old"
            return httpx.Response(401)
        assert request.headers["Authorization"] == "Bearer new"
        return httpx.Response(204)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        client = SpotifyClient(http, SpotifyAuth(http, "client-id", store))
        await client.send_command(PlaybackCommand.NEXT)
    assert requests == ["/v1/me/player/next", "/api/token", "/v1/me/player/next"]


async def test_extended_playback_keyboard_controls(tmp_path) -> None:
    store = TokenStore("client-id", tmp_path)
    store.save(Tokens("access", "refresh", time() + 3600, SCOPE))
    volume, position, shuffle, repeat = 98, 2000, False, "off"
    commands = []

    def respond(request):
        nonlocal volume, position, shuffle, repeat
        if request.method == "GET":
            return player_response(
                playing=False,
                position_ms=position,
                device={"volume_percent": volume, "supports_volume": True},
                shuffle_state=shuffle,
                repeat_state=repeat,
            )
        assert request.method == "PUT"
        action = request.url.path.removeprefix("/v1/me/player/")
        params = dict(request.url.params)
        commands.append((action, params))
        if action == "volume":
            volume = int(params["volume_percent"])
        elif action == "seek":
            position = int(params["position_ms"])
        elif action == "shuffle":
            shuffle = params["state"] == "true"
        elif action == "repeat":
            repeat = params["state"]
        else:
            pytest.fail(f"Unexpected command: {action}")
        return httpx.Response(204)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        auth = SpotifyAuth(http, "client-id", store)
        client = SpotifyClient(http, auth)
        app = SpotiApp(
            LivePlayback(client.get_playback, auth.sign_in, client.send_command)
        )
        async with app.run_test() as pilot:
            await app.workers.wait_for_complete()
            await pilot.press("ctrl+g")
            modes = app.screen.query_one("#playback-modes", Static)
            bar = app.screen.query_one("#progress", ProgressBar)
            assert mode_icons(modes) == [("⇄", False), ("↻", False)]
            await pilot.pause()
            hints = str(app.screen.query_one("#shortcuts", Static).render())
            assert "^g browse" in hints
            assert all(
                label not in hints
                for label in (
                    "search",
                    "library",
                    "volume",
                    "seek",
                    "restart",
                    "shuffle",
                    "repeat",
                    "connect",
                )
            )
            await pilot.press("question_mark")
            assert isinstance(app.screen, ShortcutHelp)
            help_text = app.screen.contents.plain
            for shortcut in (
                "s  Restart",
                "Shift+S  Shuffle",
                "Shift+R  Repeat",
                "r  Connect/Retry",
            ):
                assert shortcut in help_text
            await pilot.press("escape")
            await pilot.press("/", "L", "+", "-", "h", "l")
            assert app.screen.query_one("#playback-modes", Static) is modes
            assert not commands
            await pilot.press("ctrl+g", "tab", "+", "-", "h", "l")
            await app.workers.wait_for_complete()
            assert not commands
            await pilot.press("ctrl+g")

            for command in (
                PlaybackCommand.VOLUME_UP,
                PlaybackCommand.VOLUME_UP,
                PlaybackCommand.VOLUME_DOWN,
                PlaybackCommand.SEEK_BACK,
                PlaybackCommand.SEEK_FORWARD,
            ):
                await app.playback.command(command)
            # Icons are gold while a mode is on and muted while it is off.
            for key, icons in (
                ("S", [("⇄", True), ("↻", False)]),
                ("S", [("⇄", False), ("↻", False)]),
                ("R", [("⇄", False), ("↻", True)]),
                ("R", [("⇄", False), ("↻¹", True)]),
                ("R", [("⇄", False), ("↻", False)]),
            ):
                await pilot.press(key)
                await app.workers.wait_for_complete()
                assert mode_icons(modes) == icons
            assert bar.progress == 5

            volume, position = 3, 178000
            await pilot.press("r")
            await app.workers.wait_for_complete()
            await app.playback.command(PlaybackCommand.VOLUME_DOWN)
            await app.playback.command(PlaybackCommand.SEEK_FORWARD)
            assert int(app.playback.position) == 179
    assert commands == [
        ("volume", {"volume_percent": "100"}),
        ("volume", {"volume_percent": "95"}),
        ("seek", {"position_ms": "0"}),
        ("seek", {"position_ms": "5000"}),
        ("shuffle", {"state": "true"}),
        ("shuffle", {"state": "false"}),
        ("repeat", {"state": "context"}),
        ("repeat", {"state": "track"}),
        ("repeat", {"state": "off"}),
        ("volume", {"volume_percent": "0"}),
        ("seek", {"position_ms": "179999"}),
    ]


async def test_unsupported_extended_actions_do_not_send_writes(tmp_path) -> None:
    store = TokenStore("client-id", tmp_path)
    store.save(Tokens("access", "refresh", time() + 3600, SCOPE))

    def respond(request):
        assert request.method == "GET"
        return player_response(
            device={"volume_percent": 50, "supports_volume": False},
            shuffle_state=False,
            repeat_state="off",
            actions={
                "disallows": {
                    "seeking": True,
                    "toggling_shuffle": True,
                    "toggling_repeat_context": True,
                }
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        client = SpotifyClient(http, SpotifyAuth(http, "client-id", store))
        playback = LivePlayback(client.get_playback, send=client.send_command)
        await playback.refresh()
        for command, message in (
            (PlaybackCommand.VOLUME_UP, "does not support volume control"),
            (PlaybackCommand.SEEK_FORWARD, "does not allow"),
            (PlaybackCommand.TOGGLE_SHUFFLE, "does not allow"),
            (PlaybackCommand.CYCLE_REPEAT, "does not allow that repeat change"),
        ):
            await playback.command(command)
            assert message in playback.message


async def test_now_playing_loads_and_updates_album_artwork(tmp_path) -> None:
    images = {}
    for name, color in (("first", "red"), ("second", "blue")):
        image = BytesIO()
        Image.new("RGB", (8, 8), color).save(image, format="PNG")
        images[name] = image.getvalue()

    requests = []
    album = "first"
    playing = True
    started = asyncio.Event()
    release = asyncio.Event()
    store = TokenStore("client-id", tmp_path / "tokens")
    store.save(Tokens("token", "refresh", time() + 3600, SCOPE))

    async def respond(request):
        if str(request.url) == PLAYER_URL:
            return httpx.Response(
                200,
                json={
                    "item": {
                        "name": album,
                        "duration_ms": 60_000,
                        "album": {"images": [{"url": f"https://i.scdn.co/{album}"}]},
                    },
                    "is_playing": playing,
                },
            )
        assert "Authorization" not in request.headers
        name = request.url.path.removeprefix("/")
        requests.append(name)
        if name == "first" and requests == ["first"]:
            started.set()
            await release.wait()
        if name == "timeout":
            raise httpx.ReadTimeout("Artwork request timed out", request=request)
        return httpx.Response(200, content=images.get(name, b"invalid image"))

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        client = SpotifyClient(http, SpotifyAuth(http, "client-id", store))
        app = SpotiApp(LivePlayback(client.get_playback), artwork_http=http)
        async with app.run_test() as pilot:
            await asyncio.wait_for(started.wait(), timeout=2)
            await pilot.press("ctrl+g")
            artwork = app.screen.query_one(AlbumArtwork)
            await pilot.resize_terminal(80, 30)
            assert artwork.is_loading
            frame = str(artwork.render())
            await pilot.pause(0.25)
            assert str(artwork.render()) != frame
            section_height = artwork.size.height

            async def refresh():
                await pilot.press("r")
                await app.workers.wait_for_complete()
                await pilot.pause()

            album = "second"
            await refresh()
            release.set()
            await pilot.pause()
            assert not artwork.is_loading
            cover = artwork.render()
            assert str(cover).splitlines() == ["▀" * 28] * 14
            colors = {
                segment.style.color
                for y in range(artwork.size.height)
                for segment in artwork.render_line(y)
                if "▀" in segment.text
            }
            assert colors == {Color.parse("#0000ff")}
            assert artwork.size.height == section_height
            await pilot.resize_terminal(20, 30)
            narrow_width = artwork.content_size.width // 2 * 2
            assert narrow_width < 28
            assert str(artwork.render()).splitlines() == ["▀" * narrow_width] * (
                narrow_width // 2
            )
            await pilot.resize_terminal(80, 30)
            assert str(artwork.render()) == str(cover)
            cover = artwork.render()

            playing = False
            await refresh()
            assert artwork.render() is cover
            assert requests == ["first", "second"]

            for album in ("invalid", "timeout"):
                await refresh()
                assert not artwork.is_loading
                assert str(artwork.render()) != str(cover)
                assert artwork.size.height == section_height

            album = "second"
            await refresh()
            assert str(artwork.render()) == str(cover)
            assert requests == ["first", "second", "invalid", "timeout"]
