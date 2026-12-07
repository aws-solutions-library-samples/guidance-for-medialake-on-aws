# Transcript Slice Append

Adds one chunk's transcript cues to a transcript lane (`audio.transcript` by default) that
grows while a video is still uploading. Streaming Transcode announces a padded audio stem
per transcript chunk; one Streaming Transcript run per chunk transcribes it and hands the
cues to this node, which publishes them as the chunk's slice of the lane.

## How it works

- Moves each cue onto the asset timeline (Stem Offset) and keeps only the words that START
  inside the chunk's slice. The stem's padding (a couple of seconds either side) belongs to
  the neighbouring chunks, whose own stems carry it with the context around it, so each word
  is published once. A cue that crosses the slice edge (Amazon Transcribe returns one cue
  for unpaused speech, found live) is cut to its words inside the slice; the Models Service
  returns cue times only, so a word's time is estimated from its position in the cue's text.
  Ids are deterministic per slice, so a re-run replaces its own rows.
- Reads the lane's production version, keeps every row that does not start in this slice,
  adds this chunk's cues and publishes the result with that version as its base. The Asset
  Service refuses the write when another chunk published in between; the node reads again
  and retries.
- Reads the lane back and confirms its slice is there. That covers two chunks both creating
  a lane that does not exist yet, and a lane over 1,000 rows (published as an assembly,
  which takes no base).

## Gotchas

- Every chunk publishes a full lane version: a 1 h video in 15 s chunks makes 240 versions.
  Slice writes that replace a range in place (the live-source lane model) remove that; the
  templates switch to them when they land.
- A cue longer than the stem's tail padding that starts near the end of a slice is
  transcribed from a truncated stem; keep the padding at least as long as a typical cue.
