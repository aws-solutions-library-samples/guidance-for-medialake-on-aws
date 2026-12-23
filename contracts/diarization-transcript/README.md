# Diarization transcript contract

The speaker-attributed transcript document a diarization producer writes to S3 as
`final_transcript.json`, and a reader fetches through a pointer stored on the asset. Its shape
was read off a real Media2Cloud V6 (m2cv6) execution; `build-diarization-output` emits the same
shape, which is what makes the native diarization subgraph a drop-in for the external state
machine with no change to any reader.

## Parties

| Role | Where |
|---|---|
| Producer | `extensions/nodes/build-diarization-output/*/src/transcript.py` |
| Reader | `load-output`'s `diarization-json` preset, every version |
| Reader | every shipped body that configures `load-output` against the `speech.diarization-output` or `speech.diarization` namespace |
| Scorer | `scripts/diarization_parity.py` (`REQUIRED_*_FIELDS`) |

All four are checked against the one schema by `contracts/tests/test_diarization_transcript.py`,
registered as the `diarization-transcript` consumer and re-run by
`contracts/scripts/validate-consumers.sh` whenever any of their paths change.

## Rules a reader must follow

- `speaker_id: ""` means **unattributed**. Native producers keep those rows (they have text; only
  the voice did not cluster). m2cv6 never emits them. Treat `""` as no speaker, never as a speaker
  named `""`.
- `language_confidence: null` means **not detected**, which is distinct from `0`.
- Sentence `confidence` and word `probability` are nullable. `null` means no ASR measurement was
  aligned to that sentence or word; readers must not reinterpret it as zero confidence.
- `confidence_coverage` reports the document-wide share of aligned words carrying measured ASR
  probability, while `confidence_method` names the aggregation method.
- `word_id_range` is **not portable**: m2cv6 writes inclusive `[first, last]`, native writes
  half-open `[first, last+1)`. No registered reader uses it; do not start.
- `words` is optional. A conforming producer may omit it.
- Open content: ignore fields you do not know.

## Fixtures

`fixtures/m2cv6.valid.json` and `fixtures/native.valid.json` are the checked-in parity pair from
a Media2Cloud v6 and native diarization run on the same input. They are SHAPE fixtures. The native
one predates the `language_confidence` fix and reports `0.0`; it is still a conforming document,
and it is kept because it is the artefact the parity findings were written against.

## Not covered

The `global_speakers.json` side-car. It differs deliberately — m2cv6 writes `source_audio_key`,
native writes `source_audio_uri` because a key without its bucket is not an address (see
`parity-findings.md`) — and no reader consumes it. Contract it when something does.
