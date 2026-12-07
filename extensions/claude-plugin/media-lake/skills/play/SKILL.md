---
name: play
description: Give the user a link that opens Media Lake's player on an asset, optionally at a moment. Use when the user asks to watch, play, open, see or "show me" an asset or a moment found in search or in a transcript.
---

# Playback links

Tool: `mcp__plugin_media-lake_media-lake__medialake-api___get_playback`.

In Claude Desktop and claude.ai, a `get_playback` result renders as an **inline player** in the
conversation: the video opens at the start time with the span highlighted, the transcript sits
beside it when the asset has one (the current line follows playback; a click seeks), and an "Open
in Media Lake" button. Elsewhere (Claude Code), the result is a link into Media Lake's own player. You never
see a media file URL either way; the player receives its short-lived URL from Media Lake directly.

## Always

1. Call `get_playback` with the `asset_id`, and with `startMs` and `endMs` (milliseconds) when
   the user means a moment: the times from a search hit or a segment row. Pass nothing else.
2. Read `status` and tell the user:
   - `ready`: the link opens the player at the moment.
   - `not_ready`: a playable version is still being produced; the link opens the asset page and
     playback may not be available yet.
   - `unavailable`: there is no playable version; the link opens the asset page only.
3. Say that the player opens **at** the start time and **highlights** the span to the end time.
   It does not stop at the end time (`clipEnforced` is `false`).
4. Where the inline player shows, say the video is above and give the link for opening it in
   Media Lake. Elsewhere, say that playback has not started and the user opens the link.

## Never

- Never build, shorten, edit or "fix" a player URL. Use `playerUrl` exactly as returned.
- Never ask for, infer or compose a media file URL (`s3://`, signed URLs, download links).
- Never promise what the player will show beyond what `status` says.

If `get_playback` fails with `INVALID_TIME_RANGE`, the times are outside the asset. Re-read the
moment from the search hit or segment row (they are milliseconds) rather than retrying with a
guess.
