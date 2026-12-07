# Parse & Validate Subtitles

`subtitle-parse` · latest **1.0.0** · runs as `lambda`

> Parses a delivered subtitle/caption file (srt, vtt, ttml, itt, dfxp, sbv, lrc, scc, smi, ass, ssa, sub) into normalized cues with speakers preserved (WebVTT <v> voices, TTML/ITT ttm:agent, SSA Name,…

Parses a delivered subtitle/caption file (srt, vtt, ttml, itt, dfxp, sbv, lrc, scc, smi, ass, ssa, sub) into normalized cues with speakers preserved (WebVTT <v> voices, TTML/ITT ttm:agent, SSA Name, NAME: prefixes), validates them (overlaps, non-positive durations, out-of-order cues, empty cues, reading speed, duplicates) into an honest report, and emits segment-write items for the text.subtitles lane plus a normalized WebVTT intermediate for the video player. Validation findings never fail the node.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `source` |  | The subtitle file to parse. Resolved from the run's subject (source/original) or an explicit Source URI. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `segments` |  | output.segments is the {uri, total_items, sha256} artifact reference to the text.subtitles lane rows, for update-asset-metadata's itemsSourceUri. Staged rather than inline because a broadcast episode is thousands of cues, which neither Step Functions state nor the segments route's 1,000-item cap will carry in one call. |
| `validation` |  | output.validation — {status: ok\|warnings\|errors, error_count, warning_count, findings[{severity, code, cue, at_ms, message}]}. |
| `webvtt` |  | output.webvtt.uri — execution-scoped normalized WebVTT (with <v Speaker> spans) for a downstream copy/register as a text/caption representation. |
| `summary` |  | output.summary — format, language, cue_count, duration_ms, speakers[], validation_status and counts, for the asset-grain metadata write. |
| `summary_metadata` |  | output.summary_metadata — the subtitle.summary namespace value shaped to the catalog block (sourceFormat, language, validationStatus, errorCount, warningCount, cueCount, durationMs, speakerCount, speakers, findings[{severity, code, cue, atMs, message}]) for update-asset-metadata at grain=asset. |
| `failure` |  | Emitted when the source is missing, oversized, or not a recognisable subtitle format. Validation findings are NOT failures. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `source_uri` | Source URI | `text` | config | `` |  | Optional explicit s3:// URI of the subtitle file. Leave blank to auto-resolve from the run's subject (source/original). |
| `asset_id` | Asset ID | `text` | config | `` |  | Asset the cues belong to. Defaults to the ingest asset id resolved from the upstream payload. |
| `format` | Format Override | `text` | config | `` |  | Optional format token (srt, vtt, ttml, itt, dfxp, sbv, lrc, scc, smi, ass, ssa, sub). Defaults to the source extension, corrected by a byte sniff. |
| `language` | Language Override | `text` | config | `` |  | BCP-47 language tag for the cues. Defaults to the file's own declaration (TTML xml:lang) when present. |
| `max_chars_per_second` | Reading Speed Ceiling (cps) | `number` | config | `20` |  | Cues above this many characters per second are flagged as a reading-speed warning. 20 is the common broadcast guideline. |
| `min_cue_duration_ms` | Minimum Cue Duration (ms) | `number (integer)` | config | `800` |  | Cues shorter than this are flagged as too short to read. |
| `max_source_bytes` | Max Source Bytes | `number (integer)` | config | `16777216` |  | Refuse sources above this size. A subtitle file is small by nature. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Parses a delivered subtitle/caption file (srt, vtt, ttml, itt, dfxp, sbv, |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
