# Speech transcript contract

The canonical speaker-attributed transcript document a self-hosted speech model writes to S3,
and a stitching/linking node rewrites. `speech-transcript.v1` is the container contract for
MOSS-Transcribe-Diarize: one **window** document written by the serving container
(`result.json`), and the asset-wide **stitched** / **relinked** documents the two new nodes
produce. Times are **seconds on the asset timeline** — the serving container adds the request
region's start back before writing, so no downstream offset arithmetic is needed.

## Parties

| Role | Where |
|---|---|
| Producer (window) | the `moss-transcribe-diarize-serving` container (writes `result.json`) |
| Reader + producer (stitched) | `extensions/nodes/stitch-diarized-windows/*/src/**` |
| Reader + producer (relinked) | `extensions/nodes/link-speakers-by-voiceprint/*/src/**` |
| Semantic validator | `validate.py` — imported by both nodes to check what they fetch and emit |

The schema (shape) and `validate.py` (invariants JSON Schema cannot express) are checked by
`contracts/tests/test_speech_transcript.py`. Both nodes are registered as consumers
(`stitch-diarized-windows`, `link-speakers-by-voiceprint`) and re-run by
`contracts/scripts/validate-consumers.sh` whenever the contract or either node's `src/` changes.

## Rules a reader must follow

- `capabilities.diarization: false` ⇒ `speakers` is `[]` and every segment `speaker_id` is
  `null`. `capabilities.word_timestamps: false` ⇒ every segment `words` is `null`. MOSS is
  segment-only with native diarization, so a MOSS document always has `word_timestamps: false`
  and `diarization: true`.
- `confidence` is **always `null`** — the model reports none, and a fabricated value must never
  appear.
- `speaker_scope`: `window` for a raw container document (speaker `link_method` is `null`);
  `asset` when every speaker is linked asset-wide; `window_partial` when at least one speaker
  could not be linked (`link_method: none`).
- `speaker_id` is `S01…` in a window document (window-local) and `SPEAKER_00…` in a stitched
  document (asset-global, first-appearance order); `native_label` preserves the model's own
  local `Sxx` label.
- Segments are sorted by `start`, with `0 <= start <= end <= duration_seconds + 0.5`, and
  `segment_id` values are contiguous `seg_00000…` in time order.
- Acoustic events live in `events[]` and never inside a segment's `text`.
- `incomplete_reason` names WHY coverage is short, because each has a different fix:
  `token_budget_exhausted` — the budget cut generation off (raise the budget); `early_stop` —
  the model emitted end-of-sequence under budget while minutes of the region were still
  untranscribed (use shorter windows; measured on a 46-minute episode in one pass);
  `window_failed` — a stitched document's window produced nothing.
- `seams` is non-empty only on a stitched document (more than one window).
- `metrics` and `provenance` fields are nullable; a metric is never fabricated.
- Open content: ignore fields you do not know (every valid fixture carries an `x_`-prefixed
  unknown to lock this in).

## Fixtures

- `fixtures/moss.window.valid.json` — one MOSS window (window-local `S01`/`S02`, no seams).
- `fixtures/moss.stitched.valid.json` — a two-window stitched document (asset-global
  `SPEAKER_xx`, one seam, overlap linking).
- `fixtures/invalid/*.json` — one per invariant: negative start, end before start, `words`
  while `word_timestamps` is false, `speakers` while `diarization` is false, and a missing
  `status`. Each is rejected by the schema, the semantic validator, or both.

