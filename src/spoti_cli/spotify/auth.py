import asyncio
import base64
import hashlib
import json
import os
import secrets
import stat
import tempfile
import webbrowser
from dataclasses import asdict, dataclass
from pathlib import Path
from time import time
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from .errors import SignInRequired, SpotifyError

ACCOUNTS = "https://accounts.spotify.com"
CALLBACK_HOST = "127.0.0.1"
CALLBACK_PORT = 8888
CALLBACK_PATH = "/callback"
REDIRECT_URI = f"http://{CALLBACK_HOST}:{CALLBACK_PORT}{CALLBACK_PATH}"
READ_SCOPE = "user-read-playback-state"
MODIFY_SCOPE = "user-modify-playback-state"
PLAYLIST_SCOPE = "playlist-read-private"
COLLABORATIVE_SCOPE = "playlist-read-collaborative"
RECENT_SCOPE = "user-read-recently-played"
LIBRARY_SCOPE = "user-library-read"
LIBRARY_MODIFY_SCOPE = "user-library-modify"
PLAYLIST_PUBLIC_EDIT_SCOPE = "playlist-modify-public"
PLAYLIST_PRIVATE_EDIT_SCOPE = "playlist-modify-private"
PLAYLIST_EDIT_SCOPES = (PLAYLIST_PUBLIC_EDIT_SCOPE, PLAYLIST_PRIVATE_EDIT_SCOPE)
SCOPE = " ".join(
    (
        READ_SCOPE,
        MODIFY_SCOPE,
        PLAYLIST_SCOPE,
        LIBRARY_SCOPE,
        LIBRARY_MODIFY_SCOPE,
        COLLABORATIVE_SCOPE,
        RECENT_SCOPE,
        *PLAYLIST_EDIT_SCOPES,
    )
)


@dataclass(frozen=True)
class Tokens:
    access_token: str
    refresh_token: str
    expires_at: float
    scope: str = READ_SCOPE


class _RefreshRejected(SignInRequired):
    """Spotify no longer accepts the refresh token that was sent."""


class TokenStore:
    def __init__(self, client_id: str, directory: Path | None = None) -> None:
        directory = directory or Path.home() / ".local/state/spoti-cli"
        key = hashlib.sha256(client_id.encode()).hexdigest()
        self.path = directory / f"{key}.json"

    def _prepare_directory(self) -> None:
        directory = self.path.parent
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode):
            raise OSError("Token directory must be a real directory")
        if os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
            raise OSError("Token directory must be private")

    def load(self) -> Tokens | None:
        try:
            self._prepare_directory()
            info = self.path.lstat()
            if not stat.S_ISREG(info.st_mode):
                raise OSError("Token file must be a regular file")
            if os.name == "posix" and (
                info.st_uid != os.getuid() or info.st_mode & 0o077
            ):
                raise OSError("Token file must be private")
            data = json.loads(self.path.read_text(encoding="utf-8"))
            access, refresh, expiry = (
                data["access_token"],
                data["refresh_token"],
                data["expires_at"],
            )
            if not isinstance(access, str) or not isinstance(refresh, str):
                return None
            scope = data.get("scope", READ_SCOPE)
            if not isinstance(scope, str) or not access or not refresh:
                return None
            return Tokens(access, refresh, float(expiry), scope)
        except (FileNotFoundError, KeyError, TypeError, ValueError):
            return None
        except OSError:
            raise SpotifyError("Cannot read the private Spotify token store.") from None

    def save(self, tokens: Tokens) -> None:
        temporary = None
        try:
            self._prepare_directory()
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.path.parent, delete=False
            ) as file:
                temporary = Path(file.name)
                json.dump(asdict(tokens), file)
            temporary.replace(self.path)
        except OSError:
            raise SpotifyError("Cannot save the private Spotify token store.") from None
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def clear(self) -> None:
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            raise SpotifyError(
                "Cannot clear the private Spotify token store."
            ) from None


async def receive_code(url: str, state: str) -> str:
    result = asyncio.get_running_loop().create_future()
    connections = set()

    async def handle(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        connections.add(writer)
        try:
            async with asyncio.timeout(3):
                line = await reader.readline()
                parts = line.decode("ascii").split()
                if len(parts) != 3 or parts[0] != "GET":
                    return
                target = urlsplit(parts[1])
                query = parse_qs(target.query, keep_blank_values=True)
                received = query.get("state", [])
                valid = (
                    target.path == CALLBACK_PATH
                    and len(received) == 1
                    and secrets.compare_digest(received[0].encode(), state.encode())
                )
                codes = query.get("code", [])
                code = codes[0] if len(codes) == 1 else None
                if not valid:
                    status, body = "400 Bad Request", "Invalid OAuth callback."
                elif code and "error" not in query:
                    status, body = "200 OK", "Spotify authorized. Return to Spoti CLI."
                    if not result.done():
                        result.set_result(code)
                else:
                    status, body = (
                        "400 Bad Request",
                        "Spotify sign-in was not completed.",
                    )
                    if not result.done():
                        result.set_exception(SpotifyError(body))
                writer.write(
                    f"HTTP/1.1 {status}\r\nContent-Type: text/plain; charset=utf-8\r\n"
                    f"Cache-Control: no-store\r\nConnection: close\r\n"
                    f"Content-Length: {len(body)}\r\n\r\n{body}".encode()
                )
                await writer.drain()
        except (OSError, ValueError, TimeoutError):
            pass
        finally:
            writer.close()
            connections.discard(writer)

    try:
        async with await asyncio.start_server(
            handle, CALLBACK_HOST, CALLBACK_PORT
        ) as server:
            try:
                async with asyncio.timeout(120):
                    if not await asyncio.to_thread(webbrowser.open, url):
                        raise SpotifyError(
                            "Could not open a browser for Spotify sign-in."
                        )
                    return await result
            finally:
                server.close()
                for writer in connections:
                    writer.close()
    except TimeoutError:
        raise SpotifyError("Spotify sign-in timed out.") from None
    except OSError:
        raise SpotifyError(
            f"Cannot open the Spotify callback on port {CALLBACK_PORT}."
        ) from None


class SpotifyAuth:
    def __init__(
        self, http: httpx.AsyncClient, client_id: str, store: TokenStore
    ) -> None:
        self.http = http
        self.client_id = client_id
        self.store = store
        self._tokens: Tokens | None = None
        self._lock = asyncio.Lock()
        self._refreshing: asyncio.Task[Tokens] | None = None

    async def finish_refresh(self, timeout: float | None = None) -> None:
        """Wait for a refresh whose caller was cancelled, so its tokens are saved."""
        if self._refreshing is not None and not self._refreshing.done():
            await asyncio.wait({self._refreshing}, timeout=timeout)

    async def sign_in(self) -> None:
        async with self._lock:
            await self.finish_refresh()
            verifier = secrets.token_urlsafe(64)
            challenge = (
                base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
                .decode()
                .rstrip("=")
            )
            state = secrets.token_urlsafe(32)
            params = {
                "client_id": self.client_id,
                "response_type": "code",
                "redirect_uri": REDIRECT_URI,
                "scope": SCOPE,
                "state": state,
                "code_challenge_method": "S256",
                "code_challenge": challenge,
            }
            code = await receive_code(
                f"{ACCOUNTS}/authorize?{urlencode(params)}", state
            )
            await self._exchange(
                {
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": REDIRECT_URI,
                    "code_verifier": verifier,
                }
            )

    def has_scopes(self, *scopes: str) -> bool:
        tokens = self._tokens or self.store.load()
        return tokens is not None and set(scopes).issubset(tokens.scope.split())

    async def access_token(
        self,
        rejected: str | None = None,
        *,
        modify: bool = False,
        read_playlist: bool = False,
        read_library: bool = False,
        modify_library: bool = False,
        list_playlists: bool = False,
        read_recent: bool = False,
        playlist_edit_scopes: tuple[str, ...] = (),
    ) -> str:
        async with self._lock:
            await self.finish_refresh()
            tokens = self._tokens or self.store.load()
            if tokens is None:
                raise SignInRequired("Connect your Spotify account.")
            if not set(playlist_edit_scopes).issubset(tokens.scope.split()):
                raise SignInRequired("Spotify needs permission to edit playlists.")
            if read_recent and RECENT_SCOPE not in tokens.scope.split():
                raise SignInRequired(
                    "Spotify needs permission to read your listening history."
                )
            if list_playlists and not {PLAYLIST_SCOPE, COLLABORATIVE_SCOPE}.issubset(
                tokens.scope.split()
            ):
                raise SignInRequired(
                    "Spotify needs permission to list private and collaborative playlists."
                )
            if modify and MODIFY_SCOPE not in tokens.scope.split():
                raise SignInRequired("Press r to authorize playback controls.")
            if read_playlist and PLAYLIST_SCOPE not in tokens.scope.split():
                raise SignInRequired(
                    "Spotify needs permission to read playlist tracks."
                )
            if modify_library and LIBRARY_MODIFY_SCOPE not in tokens.scope.split():
                raise SignInRequired(
                    "Spotify needs permission to save or remove library items."
                )
            if read_library and LIBRARY_SCOPE not in tokens.scope.split():
                raise SignInRequired(
                    "Spotify needs permission to read your saved library."
                )
            if self._usable(tokens, rejected):
                self._tokens = tokens
                return tokens.access_token
            # Spotify may replace the refresh token as soon as it gets the request, so
            # cancelling the caller must not discard the response.
            self._refreshing = asyncio.create_task(self._refresh(tokens, rejected))
            tokens = await asyncio.shield(self._refreshing)
            if not set(playlist_edit_scopes).issubset(tokens.scope.split()):
                raise SignInRequired("Spotify needs permission to edit playlists.")
            if read_recent and RECENT_SCOPE not in tokens.scope.split():
                raise SignInRequired(
                    "Spotify needs permission to read your listening history."
                )
            if modify and MODIFY_SCOPE not in tokens.scope.split():
                raise SignInRequired("Press r to authorize playback controls.")
            if read_playlist and PLAYLIST_SCOPE not in tokens.scope.split():
                raise SignInRequired(
                    "Spotify needs permission to read playlist tracks."
                )
            if modify_library and LIBRARY_MODIFY_SCOPE not in tokens.scope.split():
                raise SignInRequired(
                    "Spotify needs permission to save or remove library items."
                )
            if read_library and LIBRARY_SCOPE not in tokens.scope.split():
                raise SignInRequired(
                    "Spotify needs permission to read your saved library."
                )
            if list_playlists and not {PLAYLIST_SCOPE, COLLABORATIVE_SCOPE}.issubset(
                tokens.scope.split()
            ):
                raise SignInRequired(
                    "Spotify needs permission to list private and collaborative playlists."
                )
            return tokens.access_token

    @staticmethod
    def _usable(tokens: Tokens, rejected: str | None) -> bool:
        return tokens.expires_at > time() + 30 and tokens.access_token != rejected

    def _saved_tokens(self) -> Tokens | None:
        try:
            return self.store.load()
        except SpotifyError:
            return None

    async def _refresh(self, tokens: Tokens, rejected: str | None) -> Tokens:
        # Another running copy of the app may have refreshed and saved newer tokens.
        saved = self._saved_tokens()
        if saved is not None and saved.expires_at > tokens.expires_at:
            tokens = saved
        while not self._usable(tokens, rejected):
            try:
                return await self._exchange(
                    {
                        "grant_type": "refresh_token",
                        "refresh_token": tokens.refresh_token,
                    },
                    tokens.refresh_token,
                    tokens.scope,
                )
            except _RefreshRejected:
                saved = self._saved_tokens()
                if saved is None or saved.refresh_token == tokens.refresh_token:
                    self._tokens = None
                    self.store.clear()
                    raise
                tokens = saved
        self._tokens = tokens
        return tokens

    async def _exchange(
        self, form: dict[str, str], refresh_token: str = "", scope: str = SCOPE
    ) -> Tokens:
        try:
            response = await self.http.post(
                f"{ACCOUNTS}/api/token", data={**form, "client_id": self.client_id}
            )
        except httpx.RequestError:
            raise SpotifyError("Cannot reach Spotify Accounts.") from None
        try:
            data = response.json()
            if not isinstance(data, dict):
                raise ValueError
            if (
                refresh_token
                and response.status_code == 400
                and data.get("error") == "invalid_grant"
            ):
                raise _RefreshRejected("Spotify authorization expired. Sign in again.")
            if not response.is_success:
                raise SpotifyError(
                    "Spotify rejected authorization. Check your app settings."
                )
            access = data["access_token"]
            refresh = data.get("refresh_token") or refresh_token
            if (
                not isinstance(access, str)
                or not access
                or not isinstance(refresh, str)
                or not refresh
            ):
                raise ValueError
            scope = data.get("scope", scope)
            if not isinstance(scope, str):
                raise ValueError
            tokens = Tokens(access, refresh, time() + int(data["expires_in"]), scope)
        except (TypeError, ValueError, KeyError, OverflowError):
            raise SpotifyError("Spotify returned an invalid token response.") from None
        # Keep the new tokens in memory even if saving them fails.
        self._tokens = tokens
        self.store.save(tokens)
        return tokens
