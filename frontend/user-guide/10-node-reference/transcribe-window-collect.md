# Transcribe Windows (Collect)

`transcribe-window-collect` · latest **1.0.0** · runs as `lambda`

> Gathers every window's finished transcription after a map-items fan-out of transcribe-window-submit: reads each chunk's job id off the map manifest, fetches the completed job from the Models…

Gathers every window's finished transcription after a map-items fan-out of transcribe-window-submit: reads each chunk's job id off the map manifest, fetches the completed job from the Models Service, and emits all windows' cues as one series in asset time — shaped exactly like a Models job's own output so transcribe-speech treats a windowed asset like a short one.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `map_result` |  | map-items' output (reduce strategy 'manifest'): manifest_uri, map_run_id, chunk_count, empty. Every chunk output must carry the job_id transcribe-window-submit wrote and the folded completion callback. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `transcript` |  | asr_output (segments in asset time, language, languageConfidence) for transcribe-speech's inline path, plus segments, segment_count, window_count, per-window job ids, region_count, languages_detected and the LOWEST language confidence across windows. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `failOnMissingWindow` | Fail if a window has no result | `boolean` | config | `true` |  | When true (default) a chunk whose job did not succeed — or whose output document cannot be read — fails the node. When false that window is dropped and counted in failed_windows, leaving a hole in the transcript that downstream stages will not notice; only set it if the Map's own failure policy already tolerates losses. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Gathers every window's finished transcription after a map-items fan-out of |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
