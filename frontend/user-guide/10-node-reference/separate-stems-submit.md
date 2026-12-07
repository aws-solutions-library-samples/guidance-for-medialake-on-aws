# Separate Stems (submit)

`separate-stems-submit` · latest **1.0.0** · runs as `lambda`

> Submits an audio source-separation job to the Models Service and hands back a job handle for a downstream Wait For Async Job step.

Submits an audio source-separation job to the Models Service and hands back a job handle for a downstream Wait For Async Job step. Separation runs on a scale-to-zero GPU endpoint and takes minutes, so it is asynchronous by construction — this node never blocks on the model. When the upstream music detector reports no music, the node SKIPS itself (emitting no job handle) rather than paying for a GPU run on speech-only content; the same self-skip is what keeps the three analysis chains genuinely parallel instead of forcing a Choice state into the pipeline. Detected music regions are passed through as hints: the serving container crops to them, so a two-hour asset with twelve minutes of music separates only those twelve minutes.

The Stems setting is sent with the request: a preset (two, four, six, dme) or a comma-separated list of stem ids, checked before anything is submitted. The list is provider-agnostic. The internal Demucs endpoint ignores it and returns its fixed four stems, while AudioShake (a model reference such as audioshake/vocals) runs one task target per id — and bills each target, so the default four-stem preset is four billed targets there. A multi_voice stem can carry a speaker count.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `audio` |  | Output of Audio Normalize — the canonical WAV analysis master, plus the music segments and has_music flag from Music Segment Detect. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `job_handle` |  | Models Service job reference ({event_source, job_id}) for Wait For Async Job. Null when the node self-skipped. |
| `failure` |  | Emitted when the job could not be submitted. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `model` | Separation Model | `text` | config | `audio-separation-default` |  | Models Service alias, or a providerId/providerModelId reference, for the separation capability. An alias by default, so swapping or re-pinning the model is a catalog change rather than a pipeline edit. An AudioShake reference such as audioshake/vocals runs the separation on AudioShake (the provider must be onboarded). |
| `audioUri` | Audio URI | `text` | config | `` |  | Optional explicit s3:// URI of the analysis master. Leave blank to read it from the upstream Audio Normalize output. |
| `assetId` | Asset ID | `text` | config | `` |  | Asset the separation belongs to. Defaults to the upstream asset id. |
| `stems` | Stems | `text` | config | `four` |  | Which stems to request: a preset name, or a comma-separated list of stem ids (case-insensitive, de-duplicated, at most 20). Presets: two = vocals, instrumental; four = vocals, drums, bass, other (the default); six = vocals, drums, bass, guitar, piano, other; dme = dialogue, music_fx, effects. Sent to the Models Service as input.stems and provider-agnostic: an internal Demucs endpoint ignores the list and returns its fixed stems, while AudioShake makes one task target per id (for example vocals, instrumental, drum_kit, multi_voice, dialogue). A malformed id fails the step before anything is submitted. |
| `num_speakers` | Speaker Count | `number (integer)` | config |  |  | Optional. How many speakers the multi_voice stem should separate. Sent only when multi_voice is among the stems, as that entry's numSpeakers; leave blank to let the provider decide. An integer of at least 1, or a pipeline variable reference that resolves to one. |
| `requireMusic` | Skip When No Music Detected | `boolean` | config | `true` |  | Skip the job when the upstream detector reports has_music=false. Leave on: separation on speech-only content is a GPU bill for nothing. Turn off only to force separation on an asset the detector scored as speech. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Submits an audio source-separation job to the Models Service and hands back a |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
