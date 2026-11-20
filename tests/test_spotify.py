import asyncio
import base64
import hashlib
from time import time
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from textual.widgets import ProgressBar, Static

from spoti_cli.app import SpotiApp
from spoti_cli.playback import LivePlayback
from spoti_cli.spotify import auth as auth_module
from spoti_cli.spotify.auth import REDIRECT_URI, SpotifyAuth, Tokens, TokenStore
from spoti_cli.spotify.client import PLAYER_URL, SpotifyClient
from spoti_cli.spotify.errors import RateLimited, SignInRequired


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
    assert await auth_module.receive_code(
        "https://accounts.spotify.com/authorize", "expected"
    ) == ("approved")


async def test_pkce_sign_in_and_refresh(tmp_path, monkeypatch) -> None:
    authorization = {}

    async def callback(url, state):
        authorization.update(parse_qs(urlsplit(url).query))
        assert authorization["state"] == [state]
        assert authorization["redirect_uri"] == [REDIRECT_URI]
        assert authorization["scope"] == ["user-read-playback-state"]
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


async def test_live_screen_renders_mocked_playback_and_errors(tmp_path) -> None:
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
            assert str(title.render()) == "—"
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
