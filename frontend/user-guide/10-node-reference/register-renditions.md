# Register Renditions

`register-renditions` · latest **1.0.0** · runs as `lambda`

> Copies the reframed renditions a MediaConvert completion reports into managed storage and registers each as a proxy/reframe representation of the asset, or as a new asset derived from it.

Takes the reframed renditions `mediaconvert-submit` reports on its completion leg
(`outputs[]`: URI, aspect ratio, size, framing, codec), copies each one out of the pipeline
working bucket into the managed Derived bucket, and registers it. The copy is what makes a
rendition durable: the working bucket expires objects after the deployment's
`working_artifact_expiration_days`.

Two ways to register, chosen with `save_as`:

- **`representation`** (default) — each rendition becomes a `proxy/reframe` representation of
  the parent asset, with `technical.reframe` carrying the ratio, framing and crop, and a
  `derivedFrom` pointer at the source representation. The Files rail shows one deck per ratio
  ("Reframed Copy · 9:16"). Downloads and the batch zip select them by purpose.
- **`new_asset`** — each rendition is registered as its own asset (`source: pipeline`,
  title "{parent} — 9:16") with a `DERIVED_FROM` relationship to the parent, so it shows as a
  derived asset in the graph and can be searched, collected and shared on its own.

Input is the `representations` handle of the MediaConvert completion step; the node reads
`outputs[]`, `source_asset_id` and `source_representation_id` from it. Nothing to register is
not an error: a run whose job produced no reframed output returns an empty list.

Idempotent per run: the Derived key is addressed by `(asset, representation id, version)` and
the representation id is derived from the node run and the output index, so a retry overwrites
the same object and the asset service reaffirms the same representation.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `renditions` *(required)* |  | The MediaConvert completion output: outputs[] (reframed renditions), source_asset_id and source_representation_id. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `representations` |  | One entry per registered rendition: the asset and representation it became, its ratio and managed URI. |
| `failure` |  | Emitted when a copy or registration fails |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `save_as` | Save As | `select` | config | `representation` |  | 'representation' registers each rendition as a proxy/reframe representation of the parent asset (shown in its Files rail). 'new_asset' registers each as its own asset, linked DERIVED_FROM the parent, so it can be searched, collected and shared on its own. |
| `purpose` | Purpose | `select` | config | `proxy/reframe` |  | Purpose tag for renditions registered as representations. Defaults to proxy/reframe. |
| `asset_id` | Asset Id | `text` | wired |  |  | The parent asset, when it does not arrive on the upstream payload as source_asset_id. A {{...}} reference. |
| `source_representation_id` | Source Representation Id | `text` | wired |  |  | The representation the renditions were made from (lineage), when it does not arrive on the upstream payload. A {{...}} reference. |
| `parent_title` | Parent Title | `text` | wired |  |  | new_asset only: the parent asset's title, used to name the derived assets ('{title} — 9:16'). A {{...}} reference; falls back to 'Reframed 9:16'. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Copies the reframed renditions a MediaConvert completion reports into managed |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
