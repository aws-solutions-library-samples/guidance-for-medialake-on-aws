- **agents:** `get_playback` now plays a live-source asset inline for MCP clients. The tool
  result's `_meta` carries one window of the source store's MPEG-TS segments, each with the
  store's presigned URL, and the viewer plays them with hls.js over Media Source Extensions.
  The viewer's content policy now admits requests to `https://*.amazonaws.com`, the hosts
  Media Lake's own UI admits for the same segments; set `MCP_PLAYER_SEGMENT_ORIGINS` on the
  gateway interceptor to narrow it. Only MPEG-TS video plays inline. A source whose video and
  audio are separate flows plays one video flow with the first audio flow, as an HLS master
  playlist with an alternate audio rendition; the viewer therefore carries the full hls.js
  build.
- **media:** `GET /media/tams/{assetId}/window` answers one bounded part of a live-source asset
  as a flat segment list, with the checks of the TAMS playback routes. The viewer check now
  forwards `X-ML-Run-Id` for a call through the agent gateway and keys its cache on the token
  and the run.
- **assets:** `get_playback` reports a live-source asset as `ready` once its media timeline has
  started, and checks times against a complete one's length.
