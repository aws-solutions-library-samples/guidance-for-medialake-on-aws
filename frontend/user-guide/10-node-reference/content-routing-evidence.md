# Content Routing Evidence

`content-routing-evidence` · latest **1.0.0** · runs as `lambda`

> Chooses up to 16 frames across a video's filmstrip with quality gates (black, flat, blur, duplicate) and emits them with technical facts and audio regions for content routing.

Chooses the frames a video is routed on: one per 16 normalised positions (2 %–97 %), the best
within ±3 s of the 1 fps filmstrip by black, flat, blur and near-duplicate gates. Every rejected
candidate is recorded in the evidence manifest (`evidence_uri`). Also emits the technical facts
line every classifier prompt carries and the three audio windows (15/50/85 %) the second tier
transcribes. It also selects the second tier's 32 contact-sheet frames (±2 s,
same gates) as `sheet_frames`, and the selection code lives in the node itself. A
static or near-static video (a slate, a held graphic, a locked-off shot) is routed on the few
frames that differ instead of failing; the node fails, without retries, only when no frame passes
the gates.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `trigger` |  | Any upstream that carries the asset id (asset_id) — normally a representation-registered trigger on still/filmstrip. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `evidence` |  | frames [{uri, timestampSeconds, target, batch}], technical_facts, duration_seconds, has_audio, audio_regions [{start, end}] (seconds), sheet_frames [{uri, timestampSeconds, target}], filmstrip, evidence_uri. |
| `failure` |  | Emitted when the asset has no usable filmstrip (missing, empty, or no frame passes the quality gates). |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `assetId` | Asset ID | `text` | config | `` |  | The asset to route. Leave empty to take asset_id from the upstream payload. |
| `windowSeconds` | Search Window (s) | `number` | config | `3` |  | How far either side of each target position to look for a better frame. The 1 fps filmstrip makes 3 s = 7 candidates. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Chooses 16 frames across a video's filmstrip with quality gates (black, flat, |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
