# ASR baseline — what this is, and what it is not

**Label: `whisper-small int8 greedy` (arm64 Lambda, `ORT_ENABLE_BASIC`).** Any figure taken
from here must carry that label. The lyrics-quality gate is a "measurable WER advantage on
lyrics" for MM-ALT, and beating a quantised greedy baseline is a weaker claim than beating
an fp32 beam-search one — a gate that does not say which it cleared is not a gate.

## There is no word error rate here yet, and that is not an oversight

A WER is only a WER against a **human** transcript. This repo has none: a repo-wide search
for WER/jiwer/levenshtein finds `src/wer.py`, these files, and the design docs' own
acceptance criteria. Nothing else.

Producing lyrics from memory, or from the model's own output, and calling the result a WER
would invent the measurement. So `corpus.json` marks every reference with a
`referenceKind`, and `wer.evaluate()` returns `wordErrorRate: null` for anything that is
not `ground_truth`. The refusal is structural rather than a convention someone has to
remember.

| `referenceKind` | What it gives you | What it does NOT give you |
|---|---|---|
| `ground_truth` | A real WER. The quality-gate input. | — |
| `machine_pin` | A regression detector: any non-zero distance means the decode moved. | Any quality signal at all. The model is grading itself. |

**Getting ground truth is a procurement decision, not a coding task** — licensed lyrics or
paid transcription. Until it happens, the honest statement is "no WER baseline exists;
a regression pin does".

## Why every pin is stamped with a platform

int8 greedy decode is bit-identical on repeat *within* a platform and **not portable
across** them. Measured, same six artifacts and same code:

| Platform | cues | compressionRatio |
|---|---:|---:|
| Lambda arm64 (target) | 29 | 3.65 |
| macOS arm64 (dev) | 33 | 7.14 |

Quantised kernels differ and greedy decoding turns a tie-break into a different sentence.
A pin generated anywhere but the target therefore fails on its first honest run and looks
exactly like a decode bug — which is why `platform` is compared explicitly and a mismatch
is reported as a mismatch, not as a regression.

## Regenerating a pin

Run the model on the target platform and paste the `text` verbatim. Do not tidy it: the
current pin contains a genuine decode loop (`probableLoop: true`, "Bye!" eight times) and
that repetition IS the artifact being pinned. "Improving" it would silently change what the
test detects.

```
aws lambda invoke --function-name <prefix>-<env>-audio-whisper-small-onnx \
  --cli-binary-format raw-in-base64-out \
  --payload '{"audioUri":"s3://…/asr-16k-mono.wav","language":"en"}' \
  --profile <aws-profile> --region us-east-1 out.json
```

`language` is REQUIRED — omitting it returns zero cues, because this runner cannot
auto-detect and now refuses rather than returning an empty transcript that reads as an
instrumental track.
