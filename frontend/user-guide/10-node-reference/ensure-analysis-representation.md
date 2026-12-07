# Ensure Analysis Representation

`ensure-analysis-representation` · latest **1.0.0** · runs as `lambda`

> Decides whether a speech-analysis derivative (16 kHz mono PCM, purpose analysis/speech) already exists for this asset, so a pipeline can skip re-reading the master. The derivative is…

Decides whether a speech-analysis derivative (16 kHz mono PCM, purpose analysis/speech) already exists for this asset, so a pipeline can skip re-reading the master. The derivative is identity-addressed (one deterministic representation id per asset and role, the same id audio-normalize publishes under), so the check is exact: the representation must exist, carry the purpose, match the technical profile and — when 'sourceRepresentationId' is given — be derived from that exact source representation. On a hit the output is status 'reused' with the representation's URI and identity; on a miss it is status 'produce', with the deterministic id the producer must publish under. Wire a conditional-branch on output.reused (or output.status) to route around the produce branch. This node, not step replay and not registry order, is what makes a re-run and every other speech pipeline on the same asset skip the master read.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `upstream_result` |  | Output from the upstream node or trigger. Supplies asset_id when 'assetId' is not configured (inputs.data.detail.asset_id, then inputs.data.asset_id). |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `decision` |  | output.status ('reused' \| 'produce'), output.reused (boolean), output.representation_id (the deterministic id: the existing representation on a hit, the id to publish under on a miss), output.asset_id, output.purpose, output.profile. On a hit also output.uri / output.bucket / output.key, output.version_id, output.content_hash, output.derived_from_representation_id, output.size_bytes, output.duration_seconds. On a miss, output.reason names which check failed. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `assetId` | Asset ID | `text` | config | `` |  | The asset to check. Supports {{nodes.*}} / {{assets.*}} expressions. If blank, falls back to inputs.data.detail.asset_id then inputs.data.asset_id. |
| `sourceRepresentationId` | Source representation | `text` | config | `` |  | The representation the derivative must have been made FROM — normally {{nodes.<presign>.output.representation_id}}. When set, an existing derivative whose lineage names a different source (an older master version, a proxy) is not reused. Leave empty to accept any lineage. |
| `purpose` | Purpose | `select` | config | `analysis/speech` |  | The purpose the derivative must carry. |
| `profile` | Technical profile | `text` | config | `wav-16000-1ch` |  | The technical.profile the derivative must declare. audio-normalize publishes its ASR derivative as 'wav-16000-1ch'. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Decides whether a speech-analysis derivative (16 kHz mono PCM, purpose |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
