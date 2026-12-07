# Audio Analysis (collect)

`audio-analysis-collect` · latest **1.0.0** · runs as `lambda`

> Reads a finished diarization, music detection, music identification or lyric job and writes its timeline rows as a run artifact for Update Asset Metadata.

Reads a finished Audio Analysis (submit) job and writes its result as timeline rows. Place it after the Wait For Async Job step that waits on the submit, and wire its `items_uri` output to an Update Asset Metadata step's Items Source URI (grain `segments`, Skip If Empty on). The analysis is read from the job's result, so the same collect step serves all of them:

- Speaker diarization writes one row per consecutive product speaker turn for the Speaker Turns lane (`audio.speaker-turns`). Adjacent provider segments with the exact same non-empty `SPEAKER_NN` identity merge when separated by no more than one second; touching and overlapping segments merge, while a different/invalid speaker or a larger gap is a boundary. `speaker` and `label` retain the provider's exact tag, and `confidence` is the provider's whole-file speaker-assignment score.
- Music detection writes one row per window the provider found music in for the Music Detection lane (`audio.music-detection`), labelled `Music`. Minimum Music Confidence drops windows scored below it; a window without a score is kept.
- Music identification writes one row per music event for the Music Identification lane (`audio.music-identification`). A matched event carries `title`, `artist` and `album`, plus `recordLabel`, `releaseDate` and `isrc` when the provider gave them; music nobody could match is written as `Unidentified music`, because for a rights check that is the row that matters most. Stretches without music are left out. Every row keeps every score the provider gave (`detectionConfidence`, and `identificationConfidence` for a match). Minimum Match Confidence (default 0, which keeps every match) drops a match scored below it: the event stays as `Unidentified music` without the recording's facts, keeps both scores, and is marked `matchDropped` with the `identificationThreshold` it fell under.
- Lyric alignment writes one row per sung line for the Lyrics lane (`audio.lyrics`): `label` is the line, `words` its timed words (`[{start, end, text}]` in seconds on the asset's timeline), and `language` is set when known. `words` is stored with the row but is not searchable or filterable.
- Lyric transcription writes no rows: AudioShake's transcription has no timing, and none is invented. Its text is the `lyrics_text` output.

The rows go to a run artifact rather than the step's output, because a long asset has more rows than a pipeline step can pass on. The artifact is written even when it holds no rows, so a speech-only asset (or a lyric transcription) records "nothing found" instead of failing the write. Rows are clamped to the duration the provider analysed: its fixed 10-second music windows can run past the end of the audio, and the timeline refuses a whole batch for one row that starts past the asset.

Music detection and identification also emit `has_music` and `music_segments` (`[{startMs, endMs}]` in milliseconds, merged where windows touch, at most 200) — the shape Separate Stems reads as region hints, so it separates only the minutes that hold music. Identification also emits `identified_count` (matches written as matches) and `dropped_match_count` (matches dropped under the threshold). The lyric analyses emit `lyrics_text`, `language` (the one AudioShake reported, else the one the submit step asked for), `line_count` and, for an alignment, `word_count`. Every output is present on every analysis, null where it does not apply. A failed job, or a result in a shape this step does not know, fails the step rather than writing an empty lane.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `completion_result` |  | Output of Wait For Async Job for an Audio Analysis (submit) job (carries the job handle whose metadata holds the asset id and the analysis). |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `analysis` |  | output.items_uri (the timeline rows, for Update Asset Metadata's Items Source URI), the counts, for music the has_music flag and music_segments regions Separate Stems reads, and for lyrics the lyrics_text and language. |
| `failure` |  | Emitted when the job failed or its result document is unreadable. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `assetId` | Asset ID | `text` | config | `` |  | Asset the analysis belongs to. Defaults to the asset id carried on the job handle. |
| `minConfidence` | Minimum Music Confidence | `number` | config | `0` |  | Music detection only: drop windows the provider scored below this (0 to 1). 0 keeps every window the provider reported as music, which is what a rights check wants; raise it to trade missed music for fewer false positives. A window without a score is kept. |
| `minIdentificationConfidence` | Minimum Match Confidence | `number` | config | `0` |  | Music identification only: a match the provider scored below this (0 to 1) is written as unidentified music instead of as the recording, keeping both scores and marked matchDropped. 0 (the default) keeps every match, which is what a rights review wants: a weak match is a lead. A match without a score is kept. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Reads a finished diarization, music detection, music identification or lyric |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
