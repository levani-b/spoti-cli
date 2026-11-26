import json
from time import time

import httpx
from textual.widgets import Input, OptionList, Static

from spoti_cli.app import SpotiApp
from spoti_cli.playback import LivePlayback
from spoti_cli.spotify.auth import SCOPE, SpotifyAuth, Tokens, TokenStore
from spoti_cli.spotify.client import SpotifyClient
from spoti_cli.spotify.search import SearchCategory


async def test_artist_releases_pagination_and_nested_album_playback(tmp_path) -> None:
    store = TokenStore("client-id", tmp_path)
    store.save(Tokens("access", "refresh", time() + 3600, SCOPE))
    first = {"name": "First Album", "id": "first", "release_date": "1990"}
    second = {"name": "Second Album", "id": "second", "release_date": "1992-04"}
    single = {"name": "A Single", "id": "single"}
    track = {
        "name": "Album Track",
        "uri": "spotify:track:trackid",
        "artists": [{"name": "Artist"}],
        "duration_ms": 123000,
    }
    release_requests = []
    play_requests = []

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/search":
            return httpx.Response(
                200,
                json={
                    "artists": {
                        "items": [
                            {"name": "Other Artist", "id": "other"},
                            {"name": "Artist", "id": "artist", "genres": ["rock"]},
                        ]
                    }
                },
            )
        if request.url.path == "/v1/artists/artist/albums":
            params = dict(request.url.params)
            assert params["limit"] == "10"
            group, offset = params["include_groups"], params["offset"]
            release_requests.append((group, offset))
            if group == "single":
                return httpx.Response(200, json={"items": [single], "next": None})
            if offset == "0":
                return httpx.Response(
                    200,
                    json={
                        "items": [first],
                        "next": "https://api.spotify.com/v1/artists/artist/albums?offset=10",
                    },
                )
            if release_requests.count(("album", "10")) == 1:
                return httpx.Response(500)
            return httpx.Response(200, json={"items": [first, second], "next": None})
        if request.url.path == "/v1/albums/second/tracks":
            return httpx.Response(200, json={"items": [track], "next": None})
        if request.url.path == "/v1/me/player/play":
            play_requests.append(json.loads(request.content))
            return httpx.Response(204)
        assert request.url.path == "/v1/me/player"
        if not play_requests:
            return httpx.Response(204)
        return httpx.Response(
            200,
            json={
                "item": track,
                "is_playing": True,
                "context": {"uri": "spotify:album:second"},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        auth = SpotifyAuth(http, "client-id", store)
        client = SpotifyClient(http, auth)
        playback = LivePlayback(client.get_playback, auth.sign_in, client.send_command)
        app = SpotiApp(
            playback,
            client.search,
            client.get_context_tracks,
            client.get_artist_releases,
        )
        async with app.run_test(size=(60, 20)) as pilot:
            await app.workers.wait_for_complete()
            await pilot.press("tab", "2")
            await app.workers.wait_for_complete()
            screen = app.screen
            query = screen.query_one(Input)
            query.focus()
            query.value = "artist"
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            await pilot.press("down", "enter")
            await app.workers.wait_for_complete()
            releases = screen.query_one("#artist-releases", OptionList)
            status = screen.query_one("#release-status", Static)
            metadata = screen.query_one("#detail-metadata", Static)
            assert "Genres: rock" in str(metadata.render())
            assert str(releases.get_option_at_index(0).prompt) == "  First Album · 1990"

            await pilot.press("s")
            await app.workers.wait_for_complete()
            assert str(releases.get_option_at_index(0).prompt) == "  A Single"
            await pilot.press("a")
            await app.workers.wait_for_complete()
            await pilot.press("down")
            await app.workers.wait_for_complete()
            assert "could not load artist releases (500)" in str(status.render())
            assert releases.option_count == 1
            await pilot.press("r")
            await app.workers.wait_for_complete()
            assert releases.option_count == 2
            releases.focus()
            await pilot.press("down")
            assert (
                str(releases.get_option_at_index(1).prompt) == "  Second Album · 1992"
            )
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            assert "Second Album" in str(metadata.render())
            tracks = screen.query_one("#detail-tracks", OptionList)
            tracks.focus()
            await pilot.pause()
            assert screen.focused is tracks
            assert tracks.render_line(0).text.startswith(">   1.")
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            assert "Playing · Album Track" in str(
                screen.query_one("#mini-player", Static).render()
            )

            await pilot.press("escape")
            assert screen.focused is releases
            assert releases.highlighted == 1
            assert releases.option_count == 2
            assert "Genres: rock" in str(metadata.render())
            await pilot.press("escape")
            assert screen.search.category is SearchCategory.ARTIST
            assert query.value == "artist"
            assert screen.query_one("#search-results", OptionList).highlighted == 1

    assert release_requests == [
        ("album", "0"),
        ("single", "0"),
        ("album", "0"),
        ("album", "10"),
        ("album", "10"),
    ]
    assert play_requests == [
        {"context_uri": "spotify:album:second", "offset": {"position": 0}}
    ]
