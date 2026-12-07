# Voiceprint Utterances (Batched)

Voiceprints every utterance of an asset across as many requests as the model will take. The Models Service caps one request at 200 regions (its own schema's .max(200), lower than the serving image's 256), so Submit Voiceprints refuses above that and an asset with more utterances could not be voiceprinted at all — a 61-minute asset has 441. This node replaces Submit Voiceprints -> Wait For Async Job: it grades the utterances into the same high/low tiers, splits them into batches of at most 200, submits EVERY batch before waiting on any, and waits on all of them under one budget so the wall cost is the slowest batch rather than the sum. It deliberately does NOT merge, account or write the voiceprint artifact — Collect Voiceprints does that, unchanged, so a batched asset and an unbatched one cannot disagree about the same audio.

## Inputs

- `utterances` — any. Split Sentences' output, or Diarize Segment's speech regions. Each needs numeric start/end; an id is used when present and the list index otherwise.

## Outputs

- `voiceprints` — any. items_artifact (the concatenated raw vectors, by reference rather than inline — 441 of them is over a megabyte), batch_count, the skipped utterances with their reasons, and the metadata Collect Voiceprints needs: embeddable_ids, utterance_times and utterance_quality.

Runs as `lambda`.
