# Spoti CLI

Spoti CLI is a keyboard-driven Spotify player and library browser built with Textual. It provides a compact, retro terminal interface for browsing Spotify and controlling playback.

## Screenshots

![Browser view](preview/browser.png)

<p align="center">
  <img src="preview/player.png" width="600" alt="Player view">
</p>

## Features

- Search tracks, artists, albums, and playlists.
- Browse artist releases, album and playlist tracks, Liked Songs, Saved Albums, and Recently Played.
- Play tracks and playlists, with playback progress and terminal-rendered album artwork.
- Create playlists, add or remove playlist tracks, and save or remove tracks and albums from your library.
- Control playback, including shuffle and repeat.
- On Linux, start the Spotify desktop client automatically when it is not already running.

Spotify actions depend on the account's permissions, available devices, and current Web API support. Playback control may require Spotify Premium.

## Requirements

- Python 3.12 or later
- [uv](https://docs.astral.sh/uv/)
- A Spotify account and a Spotify Developer app with Web API access
- A terminal that supports Unicode characters; Linux is required for automatic desktop-client startup

## Installation and setup

Clone the repository and install the locked dependencies:

```bash
git clone https://github.com/levani-b/spoti-cli.git
cd spoti-cli
uv sync --locked
```

In the [Spotify Developer Dashboard](https://developer.spotify.com/dashboard), create an app and add this redirect URI:

```text
http://127.0.0.1:8888/callback
```

Set the app's Client ID in the environment. The application uses OAuth Authorization Code with PKCE and does not require a client secret.

```bash
export SPOTIFY_CLIENT_ID=your_client_id
```

The application reads this environment variable directly; it does not load a `.env` file. Spotify sign-in opens in your web browser when you connect using `r`. Tokens are stored privately under `~/.local/state/spoti-cli/`.

## Run

```bash
uv run --locked spoti-cli
```

With `SPOTIFY_CLIENT_ID` configured, the Browser is the startup screen. On Linux, Spoti CLI attempts to start the Spotify desktop client if it is not already running.

## Keyboard shortcuts

Press `?` for the in-app list of shortcuts available in the current screen and context.

### Navigation and browsing

- `Ctrl+G` — Switch between Browser and Now Playing
- `Tab` / `Shift+Tab` — Move between Browser sections
- `↑` / `↓` — Navigate the focused list
- `Enter` — Submit Search, or open/play the selected item
- `Esc` — Go back
- `/` — Focus Search
- `1`–`4` — Switch Search category: Tracks, Artists, Albums, Playlists
- `L` — Open Library

### Playback

- `p` — Play or pause
- `n` / `b` — Next / previous track
- `s` — Restart the current track
- `Shift+S` — Toggle shuffle
- `Shift+R` — Cycle repeat mode
- `P` — Play the current playlist

### Item actions

- `x` — Open the context menu
- `a` — Add a selected track to a playlist; browse albums from an artist
- `f` — Save or remove the selected track or album
- `d` — Remove a selected track from an editable playlist
- `Shift+D` — Remove a playlist from your library
- `c` — Create a playlist
- `r` — Connect to Spotify or retry
- `q` — Quit
