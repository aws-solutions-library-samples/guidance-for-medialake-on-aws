# Get Entity

`get-entity` · latest **1.0.0** · runs as `lambda`

Reads entities by id, with metadata, links and key art when asked.

> Reads up to 100 entities by id, or the run's entity subject, and returns what the entity service holds. Ids it cannot read are listed as missing.

Reads entities (people, locations, series and the rest) by id and returns what the entity
service holds. Use it to bring an entity's name, type, metadata, links or key art into a
pipeline, for example before a prompt or a notification.

The node reads up to 100 ids in one `POST /entities/batch-get`. Leave **Entity IDs** empty to
read the run's entity subject, which is set when an entity started the run. With no ids and
no entity subject the step fails.

Each id is answered on its own:

- A readable entity is returned in `entities`. A **merged** entity is returned as its own row
  with `merged_into` set; the node does not follow it to the survivor. A **trashed** entity
  that the service still lets the pipeline read carries `trashed: true`.
- An id the service does not find, or will not show (for example a trashed entity), is listed
  in `missing` with its result, `not_found` or `no_access`.

**Include** adds one read per found entity: `metadata` (`GET /entities/{id}`),
`relationships` (`GET /entities/{id}/relationships`, up to 2000 links;
`relationships_complete` is false past that) and `key_art` (`GET /entities/{id}/key-art`).

The step goes out on **Entity** when at least one entity was read, and on **Not Found** when
none was. Turn on **Fail When Missing** to fail the step when any id is missing instead.

To read more than 100 ids, split them with Map Items.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | Upstream data. Entity ids arrive through the Entity IDs setting. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `entity` |  | At least one entity was read. Ids that were not are listed in missing. |
| `not_found` |  | No requested entity was read and Fail When Missing is off. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `entity_ids` | Entity IDs | `array` | either |  | Up to 100 entity ids. Empty reads the run's entity subject. | The entities to read, 1 to 100 ids. Leave empty to read the run's entity subject. |
| `include` | Include | `multiselect` | config | `[]` | Each choice adds one read per entity found. | Extra reads per found entity: its metadata, its relationships, its key art. |
| `fail_when_missing` | Fail When Missing | `boolean` | config | `false` | Off: missing ids are listed and the step goes on. | Fail the step when any requested id is not found or not readable. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-12-21 | feature | Initial release. Reads up to 100 entities by id, or the run's entity subject, with their |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
