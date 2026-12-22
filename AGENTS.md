# Repository Guidelines

## Project Structure & Module Organization

The app is a Python package in `src/spoti_cli/`, built with Textual.

- `app.py` assembles the dependencies and starts the app. `app.tcss` and `theme.py` hold the styles and colors.
- `playback.py` owns the playback snapshot, commands, and progress estimation.
- `spotify/client.py` sends Spotify Web API requests. `spotify/operations.py` lists the permissions each request needs and the message for each failure, using the errors in `spotify/errors.py`. `spotify/auth.py` handles PKCE sign-in, token storage, and refresh. `spotify/search.py` holds the result models and parsers. `spotify/desktop.py` starts the Spotify desktop client on Linux.
- `screens/` holds the Browser, Now Playing, and dialog screens. `widgets/` holds reusable widgets.
- `tests/` holds the test suite. `docs/architecture.md` explains the design. `preview/` holds the screenshots used in `README.md`.

## Development Commands

- `uv sync --locked` installs the locked dependencies. Use Python 3.12, as pinned in `.python-version`.
- `uv run --locked spoti-cli` starts the app.
- `uv run --locked pytest` runs all tests. The full run takes a few minutes, so run single files, such as `uv run --locked pytest tests/test_spotify.py`, while working.
- `uv run --locked ruff check .` lints the code, and `uv run --locked ruff format .` formats it.
- GitHub runs the same lint, format, and test checks on every push and pull request.
- After changing dependencies in `pyproject.toml`, run `uv lock` and commit `uv.lock` with it.

## Coding Style & Naming Conventions

Use four spaces for indentation, `snake_case` for functions and variables, and `UPPER_CASE` for constants. Ruff handles linting, import order, and formatting. Follow the existing module boundaries: keep Spotify requests in `spotify/` and rendering in `screens/` and `widgets/`. Use colors from `theme.py` instead of hard-coding them.

Text from Spotify, such as track and playlist names, can contain square brackets. Pass `markup=False` when showing it in notifications or `Static` widgets.

## Testing Guidelines

Add or update tests for every behavior change. Tests run without Spotify credentials: use `httpx.MockTransport` for API responses and Textual's `run_test()` for screens and key presses. For interactive changes, also try the affected controls in the app with a Spotify Premium account and an active device when possible. For rendering changes, check long titles and narrow terminals.

## Commit & Pull Request Guidelines

Use short imperative commit subjects with a type prefix, such as `feat: add playlist creation` or `fix: improve browser focus and keyboard navigation`. In pull requests, summarize the behavior change, include verification steps, link related issues when available, and attach a terminal screenshot for visible UI changes.

## Local Configuration

Follow the README to create a Spotify app and set `SPOTIFY_CLIENT_ID` in the environment. The app does not load a `.env` file. The redirect URI must be exactly `http://127.0.0.1:8888/callback`. Tokens are stored in `~/.local/state/spoti-cli/`. Never commit tokens or `.env` files.

## UI Design Direction

- Preserve the original application's retro,
  terminal-native aesthetic.
- Use minimal borders, monospace text, and
  a restrained color palette.
- Keep ANSI/pixelated album artwork as a
  signature feature.
- Prioritize keyboard-first navigation.
- Use thin round borders for panes and
  dialogs, with gold for the focused one.
- Avoid desktop-style dashboards, nested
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
