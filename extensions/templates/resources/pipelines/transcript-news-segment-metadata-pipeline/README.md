# Transcript News Segment Metadata

Logs a news programme from its diarized transcript into Story, Interview and Speaker
lanes. It is the transcript counterpart of the TwelveLabs Pegasus news pipelines, built
for A/B comparison: both write the same lane fields.

```
Manual Trigger → Load Transcript Lane (load-output, segment_lane)
  → analyze-text (async, transcript-news-segment-metadata) → wait → collect
  → normalize-partition ×3 (snap to cues) → update-asset-metadata ×3
```

- **Input:** a transcript lane on the asset (`audio.transcript` by default), e.g. from
  the Amazon Transcribe pipeline with speaker labels, or native diarization.
- **Boundaries:** the prompt's `timeSource: transcript_cues` tells the model every
  boundary is a cue time, and normalize-partition snaps any that are not.
- **Lanes:** `editorial.<kind>.transcript` by default. Point them at `editorial.stories`,
  `editorial.interviews` and `editorial.speakers` with publish mode `propose` to hold
  each run for review beside the Pegasus method's versions; compare and promote either
  from the lane's version history.
- **Speaker identity:** diarization labels are anonymous. A name comes only from what is
  said (an introduction, an address, a self-identification), and turns without one are
  written as `Unnamed spk_N`.

The model runs at temperature 0, so repeated runs over one transcript are comparable.
