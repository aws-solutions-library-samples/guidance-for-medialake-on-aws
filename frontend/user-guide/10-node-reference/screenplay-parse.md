# Parse Screenplay

`screenplay-parse` · latest **1.0.0** · runs as `lambda`

> Reads a Fountain or Final Draft screenplay and writes its narrative graph (scenes, characters, story places and their links) through the OMC import; stages the dialogue for script-align.

Reads a screenplay — Fountain, or Final Draft (FDX) — and writes its narrative graph
through the Entity Service's OMC-JSON import (`POST /entities/import/omc`):

- a **narrative scene** per scene: the heading as written, its scene number, INT/EXT and
  time of day (normalised to the catalog vocabularies) and a synopsis from the first
  action paragraph;
- a **character** per speaking role (cue extensions such as `V.O.` and `CONT'D` removed);
- a **narrative location** per story place — the part of the heading before the first
  ` - `, so every room of a house is one place;
- the `features-character` and `set-in` links, and `part-of-production` to the feature or
  episode given as **Feature or Episode**.

Identities are anchored on that production (else on the script asset) and the script's own
scene numbers, so importing a revised draft converges on the same entities instead of
duplicating them. **Import** `dry_run` reports what would be written and stores nothing;
`off` only parses.

The node also stages the parsed screenplay — every scene's dialogue in order, with the
entity id each scene landed on — for [Align Script to Cut](../script-align/README.md).

Requires the **OMC Narrative Package** template: without its scene types the node fails
and says so. PDF scripts are not read.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `source` |  | The upstream step. The script is located by Asset ID (or the payload's asset id), so this wire only orders the step. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `screenplay` |  | output.screenplay.uri is the staged screenplay — every scene with its dialogue and the entity id it landed on — for Align Script to Cut. output.scenes lists the scenes without their dialogue; output.import is what the OMC import wrote. |
| `failure` |  | The script could not be read, parsed or imported. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `asset_id` | Script Asset ID | `text` | config | `` |  | The script asset to parse. Defaults to the upstream payload's asset id, else the run's single subject. In a pipeline that runs on a cut, set it to the script's id (a trigger form value). |
| `production_entity_id` | Feature or Episode | `text` | config | `` |  | Optional entity id of the feature or episode the script is for. Its scenes are linked to it (part-of-production), and identities are anchored on it so every draft of the production converges. |
| `import_mode` | Import | `select` | config | `write` |  | write imports the narrative graph; dry_run reports what it would write without storing anything; off only parses. |
| `format` | Format | `select` | config | `auto` |  | The screenplay format. Auto reads the file extension (.fountain, .spmd, .fdx), then the bytes. |
| `source_uri` | Source URI | `text` | config | `` |  | Optional explicit s3:// URI of the script file. Leave blank to resolve the script asset's source/original. |
| `max_source_bytes` | Max Source Size (bytes) | `number (integer)` | config | `10485760` |  | Refuse a source larger than this. A feature-length script is well under a megabyte. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-10-13 | feature | First release. Reads a Fountain or Final Draft (FDX) screenplay and writes its |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
