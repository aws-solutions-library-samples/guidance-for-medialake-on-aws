- **agents:** The inline viewer shows a live-source asset's times as local wall-clock time, and
  under the video when the frame on screen was recorded, in ISO 8601 with the viewer's local
  offset (for example `2026-12-14T15:56:48-05:00`). It needs a source whose timeline declares a
  UTC or TAI clock; `get_playback` sends the instant of the asset's time 0 as `wallOriginMs`.
  Other assets keep their own time.
