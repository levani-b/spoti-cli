# Spoti CLI Architecture

Spoti CLI is a keyboard-driven Textual application that controls playback on Spotify devices. The initial design supports a small Now Playing screen and leaves room for search, queue, library, and playlist features. Revisit the module boundaries as those features take shape.

## Why rebuild

The current CLI combines synchronous requests, input handling, polling, and terminal redraws in one loop. Searching pauses playback updates, and redraws keyed to track ID miss changes such as an external pause or seek on the same track. The API helpers print directly to the terminal and conflate failed requests with empty results. Authentication refreshes on startup, leaving the running session with a token that can expire.

Textual already provides an event loop, focus handling, layout, and widget updates. Rebuilding around those primitives gives network requests, playback state, and rendering clear owners. Use the old CLI and `preview/` screenshots as references for behavior and appearance. Carry forward familiar shortcuts, the pure duration formatter, and the token refresh behavior that preserves the existing refresh token when Spotify omits a replacement.

## Initial module layout

| Module | Responsibility |
| --- | --- |
| `app.py` and `app.tcss` | Assemble dependencies, define app-level bindings and navigation, and set the terminal theme. |
| `screens/` and `widgets/` | Handle focus, render playback and status, and turn key presses into user actions. Start with Now Playing and add screens as features ship. |
| `playback.py` | Own the current playback snapshot. Coordinate refreshes, playback commands, and progress estimation. |
| `spotify/client.py` | Send requests through a shared async HTTP client with timeouts. Translate Spotify responses into small typed models and actionable errors. |
| `spotify/auth.py` | Handle browser sign-in, callback validation, token storage, and refresh. Supply valid access tokens to the API client. |

Keep these modules in one Python 3.12 package. Pass dependencies directly at startup and use dataclasses for the data the application consumes. Keep Textual imports in the UI modules so the controller and client can be exercised with fakes.

## How components interact

**Keyboard input and network work.** Textual bindings invoke actions on the active screen or app. Workers run network operations so the UI remains responsive. Playback commands go through the controller and run in order. Search can start with submission on Enter and cancel superseded requests in a dedicated worker group so late responses cannot replace newer results. [Textual workers](https://textual.textualize.io/guide/workers/)

**Playback state.** The controller reads `GET /me/player` and publishes a snapshot with the current item, device, playing state, position, duration, and available actions. Allow one refresh at a time and reconcile after commands. Prevent a poll started before a command from overwriting newer state. Between polls, estimate position with a monotonic clock while playing and update only the progress widget. Distinguish an empty playback response from a failed request. During transient errors, keep the last snapshot visible and mark it as stale. [Spotify playback state](https://developer.spotify.com/documentation/web-api/reference/get-information-about-the-users-current-playback)

**Authorization and errors.** Use Authorization Code with PKCE and an explicit loopback redirect. Validate the callback path and OAuth state, bound the wait, and store tokens in a private per-user location. Coordinate concurrent requests through a single token refresh. On an explicit `401`, refresh and retry once. On an ambiguous timeout after a playback or queue mutation, reconcile before attempting another write. Honor rate-limit backoff and surface quota exhaustion separately. Start with playback scopes and request additional permissions when features need them. [Spotify PKCE](https://developer.spotify.com/documentation/web-api/tutorials/code-pkce-flow), [redirect URIs](https://developer.spotify.com/documentation/web-api/concepts/redirect_uri), [rate limits](https://developer.spotify.com/documentation/web-api/concepts/rate-limits)

**Terminal presentation.** Use minimal borders, monospace text, restrained colors, and visible keyboard hints. Let Textual handle layout and overflow. Load artwork separately from playback polling and keep animations local to the affected widget. Confirm that terminal-cell conversion meets Spotify’s artwork requirements before using it on Spotify images. Use locally created pixel art as a placeholder while that question is open. [Spotify artwork requirements](https://developer.spotify.com/documentation/web-api/reference/get-track)

## Implementation milestones

1. **Minimal TUI with fake playback.** Show title, artist, progress, playback
   status, and key hints. Keep the familiar `p`, `n`, `b`, and `q` bindings.
   Exercise playing, paused, empty, and error states at normal and narrow
   widths. Use Textual’s headless tests for keyboard navigation.
   [Textual testing](https://textual.textualize.io/guide/testing/)
2. **Live Spotify playback.** Add PKCE sign-in, live snapshots, play and pause,
   and next and previous. Verify external state changes, expiry, missing
   devices, and permission failures. Then add seek, volume, shuffle, and
   repeat using device and action capabilities.
3. **Search and queue.** Ship track search and keyboard selection first, then
   add albums, artists, and playlists. Add queue viewing and enqueue where the
   API supports them.
4. **Library and playlists.** Add saved tracks and albums, then browse and play
   personal playlists. Verify endpoint access, ownership rules, and scopes
   for the app’s quota mode before adding playlist creation and track edits.
   Add artwork and subtle animations once the playback screen and artwork
   approach are stable.
   [Spotify Development Mode migration guide](https://developer.spotify.com/documentation/web-api/tutorials/february-2026-migration-guide),
   [quota modes](https://developer.spotify.com/documentation/web-api/concepts/quota-modes)
