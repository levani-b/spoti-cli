# Repository Guidelines

## Project Structure & Module Organization

- `main.py` runs the terminal event loop, handles key commands, and refreshes playback state.
- `spotify_api.py` wraps Spotify Web API calls for playback and search. `spotify_auth.py` handles OAuth, the local callback server, and token storage and refresh.
- `ui.py` renders the terminal interface, search results, and ANSI album art. `utils.py` contains shared helpers for image downloads, text formatting, and Linux Spotify startup.
- `preview/` holds the screenshots used in `README.md`. Dependency declarations and the lockfile live in `pyproject.toml` and `uv.lock`.

## Development Commands

- `uv sync` installs the locked dependencies. Use Python 3.12, as pinned in `.python-version`.
- `uv run --with python-dotenv python main.py` starts the CLI. The source imports `dotenv`, and `python-dotenv` is currently missing from the declared dependencies.
- `uv run python -m compileall -q main.py spotify_api.py spotify_auth.py ui.py utils.py` checks syntax without Spotify credentials.

## Coding Style & Naming Conventions

Use four spaces for indentation, `snake_case` for functions and variables, and `UPPER_CASE` for constants. Follow the existing module boundaries when adding behavior. Keep Spotify request handling in `spotify_api.py` and terminal rendering in `ui.py`. The repository has no configured formatter or linter.

## Testing Guidelines

There is no checked-in automated test suite or coverage threshold. For interactive changes, run the CLI with Spotify Premium and an active playback device. Exercise the affected controls and check that track changes refresh the display. For rendering changes, include a long track or album title and check border alignment.

## Commit & Pull Request Guidelines

Use short imperative commit subjects, following examples such as `Implement search functionality with track selection`. In pull requests, summarize the behavior change, include verification steps, link related issues when available, and attach a terminal screenshot for visible UI changes.

## Local Configuration

Follow the README to configure Spotify OAuth. Match the registered redirect URI to `SPOTIFY_REDIRECT_URI` and the local callback port. Keep `.env` and `tokens.json` out of commits.

## UI Design Direction

- Preserve the original application's retro,
  terminal-native aesthetic.
- Use minimal borders, monospace text, and
  a restrained color palette.
- Keep ANSI/pixelated album artwork as a
  signature feature.
- Prioritize keyboard-first navigation.
- Avoid desktop-style dashboards, rounded
  cards, and web-app-like controls.
- Add subtle terminal-native animations
  without excessive redraws.
- Use Textual for layout, state management,
  and event handling, not to imitate a
  graphical desktop app

## Product Scope

Spoti CLI is a keyboard-driven Spotify TUI. The following features are long-term goals and do not call for immediate implementation. Actual functionality must respect Spotify Web API limitations and permissions.

- Control playback with play, pause, skip, seek, volume, shuffle, and repeat.
- Search for tracks, albums, artists, and playlists.
- Browse and play personal playlists.
- Create playlists and add or remove tracks.
- Browse saved tracks and albums.
- View the playback queue and add tracks to it.
- Display album artwork, playback progress, and subtle terminal-native animations.
