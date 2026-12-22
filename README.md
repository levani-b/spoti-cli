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
- A Spotify account (Premium recommended for playback control)
- The Spotify desktop client, or another active Spotify device
- A terminal that supports Unicode characters; Linux is required for automatic desktop-client startup
 
## Setup
 
Spoti CLI talks to Spotify through your own Spotify Developer app. Creating one is free and takes about two minutes. You only do this once.
 
### 1. Create a Spotify app
 
1. Open the [Spotify Developer Dashboard](https://developer.spotify.com/dashboard) and log in with your Spotify account.
2. Click **Create app** and fill in the form:
   - **App name:** anything, e.g. `spoti-cli`
   - **App description:** anything, e.g. `Terminal Spotify player`
   - **Redirect URI:** paste exactly this and click **Add**:
 
     ```text
     http://127.0.0.1:8888/callback
     ```
 
   - **Which API/SDKs are you planning to use?** check **Web API**
3. Accept the terms and click **Save**.
4. Open your new app, go to **Settings**, and copy the **Client ID**.
 
You don't need the Client Secret. Spoti CLI signs in with OAuth Authorization Code with PKCE, which doesn't use one.
 
> **Why the redirect URI?** When you sign in, Spotify opens in your browser. After you approve access, Spotify sends you back to Spoti CLI, which listens briefly on `127.0.0.1:8888` to receive the sign-in result. Spotify only sends people back to addresses registered in your app, so it must match exactly, including `http`, `127.0.0.1` (not `localhost`) and the port. Port `8888` must be free while you sign in.
 
### 2. Save your Client ID
 
Spoti CLI reads the Client ID from the `SPOTIFY_CLIENT_ID` environment variable. It does not load a `.env` file. Add it to your shell config so it's set in every terminal:
 
```bash
echo 'export SPOTIFY_CLIENT_ID="your_client_id"' >> ~/.bashrc
source ~/.bashrc
```
 
Use `~/.zshrc` instead if you use zsh. Your Client ID stays on your computer and is never part of the repository.
 
## Install
 
### Option 1: install as a command (recommended)
 
```bash
uv tool install git+https://github.com/levani-b/spoti-cli
```
 
Then run from anywhere:
 
```bash
spoti-cli
```
 
If you get "command not found", run `uv tool update-shell` and open a new terminal.
 
### Option 2: run from a clone
 
```bash
git clone https://github.com/levani-b/spoti-cli
cd spoti-cli
uv run --locked spoti-cli
```
 
Tip: inside the clone, `uv tool install --editable .` makes the `spoti-cli` command use your local code, so your changes apply right away.
 
## First run
 
1. Start the app with `spoti-cli` (option 1) or `uv run --locked spoti-cli` from the clone (option 2).
2. Press `r` to connect. Spotify sign-in opens in your web browser.
3. Approve access. You're sent back to the app automatically.
 
You only sign in once. Tokens are stored privately under `~/.local/state/spoti-cli/`, and later runs connect automatically.
 
With `SPOTIFY_CLIENT_ID` configured, the Browser is the startup screen. On Linux, Spoti CLI attempts to start the Spotify desktop client if it is not already running. To turn that off, set `SPOTI_CLI_AUTOSTART=0` in your shell config.
 
### Signing in over SSH

Forward the sign-in port when you connect, then open the link that Spoti CLI shows in the browser on your own computer:

```bash
ssh -L 8888:127.0.0.1:8888 your-server
```

### Troubleshooting
 
- **"INVALID_CLIENT: Invalid redirect URI"**: the redirect URI in your Spotify app doesn't exactly match `http://127.0.0.1:8888/callback`.
- **Client ID not found**: open a new terminal, or run `source ~/.bashrc`, then check with `echo $SPOTIFY_CLIENT_ID`.
- **Nothing plays**: make sure the Spotify desktop client (or another Spotify device) is open and logged in to the same account.
 
## Update / Uninstall
 
Option 1:
 
```bash
uv tool upgrade spoti-cli     # update
uv tool uninstall spoti-cli   # uninstall
```
 
Option 2: run `git pull` inside the clone to update. To uninstall, delete the clone.
 
To also remove saved sign-in tokens, delete `~/.local/state/spoti-cli/`.
 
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
- `r` — Connect to Spotify, retry, or refresh the open library list
- `q` — Quit
 


## License

[MIT](LICENSE)
