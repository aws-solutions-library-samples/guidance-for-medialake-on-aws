# Export Segment Transcript

Reads an asset's transcript segment lane (`audio.transcript` by default, paged through the
asset service) and writes it as the rich JSON transcript the VoD transcript consumers read:
the document `build-diarization-output` registers as `text/transcript` and `load-output`
parses with `segmentsPath: sentences`. The document goes to this node's execution prefix
(`artifacts/transcript.json`) and the node outputs its `uri`; it registers no
representation.

```json
{"audio_duration_sec": null, "language": "en-US", "language_confidence": null,
 "model_variant": null, "num_global_speakers": 2, "num_sentences": 2,
 "sentences": [{"id": 0, "text": "Good evening.", "start": 1.2, "end": 2.9,
                "confidence": 0.98, "speaker_id": "w01_spk_0"}],
 "source": {"kind": "segment_lane", "asset_id": "...", "namespace": "audio.transcript",
            "alias": "production", "speaker_scope": "window", "window_count": 1}}
```

Times are seconds from the asset's timeline start (on a derived hour, the hour's first
instant), rounded to milliseconds. `words` and `word_id_range` are not written: a lane row
is a cue, and nothing downstream reads either.

- **Speaker scope.** A live hour is transcribed one Amazon Transcribe job per window, and
  each job numbers its speakers from `spk_0`, so the same label in two windows is not the
  same person. `speakerScope: window` (default) prefixes each label with the ordinal, in
  time order, of the run that wrote the row (`w03_spk_0`); a row written without a run id
  is scoped by its lane chunk. A whole-file producer has one run, so its labels stay
  consistent. `verbatim` keeps the stored label.
- **Rows dropped:** no usable time range, no positive length, or no text.
- **Empty lane.** With `failOnEmpty` off (default) the node writes an empty document and
  finishes as `skipped`; on, it fails.

Wire Load Output after it with `source: s3_uri`, `sourceUri: {{nodes.<alias>.output.uri}}`,
`segmentsPath: sentences`, `speakerField: speaker_id`, `confidenceField: confidence`.
