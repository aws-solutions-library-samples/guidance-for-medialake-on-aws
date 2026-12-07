# Connector Ingest Trigger

`connector-ingest-trigger` · latest **1.0.0** · runs as `eventbridge`

> Triggers the pipeline when a connector ingests an asset, or when a multipart upload's first part registers it and when that upload completes. Filter by connector, asset type, or sub-type.

Triggers the pipeline when new assets are ingested via a connector. Filter by connector, asset type, or sub-type.

### Ingest events (1.2.0)

**Ingest Events** selects which connector events start a run:

| Event | Fires when |
|---|---|
| Object Ingested (default) | The object is in the catalog and readable. |
| Object Ingest Started | The first part of a multipart upload registered the asset, before the upload completed (S3 GetPart intake, S3 connector 3.8.0 with `partIngest`). The asset's location is `receiving`. |
| Object Ingest Completed | That upload completed; the asset is now readable. |

Select **Started** and **Ingested** together to start one run per object, as early as
possible: a multipart upload starts on Started, anything else on Ingested, and the
Ingested event that completes an already-started upload is skipped. A run started on
Started should pass a **Wait for Ingest** step before any step that reads the whole
object. Only Object Ingested is selected by default, which behaves as 1.1.0.

### Decodable from start (1.2.0)

**Decodable From Start** filters Object Ingest Started on whether the upload can be
decoded from its first part, which the S3 connector reports (an MP4/MOV with its index
before the media, MPEG-TS, Matroska):

| Value | Starts a run |
|---|---|
| Any (default) | regardless, as 1.1.0 |
| Only decodable | only for those uploads (Streaming Video Pipeline) |
| Exclude decodable | for everything else, including events that do not carry the flag (Default Video Pipeline 2.2.0) |

### Run on (1.1.0)

**Run On** (`versions`) is unchanged in 1.2.0: Every version (the default) runs each time
an object is ingested, First version only runs when an object first becomes an asset.

## Outputs

| Handle | Types | Description |
|---|---|---|
| `trigger` |  | Emitted for each selected ingest event that matches the filter criteria |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `ingest_events` | Ingest Events | `multiselect` | config | `["ObjectIngested"]` |  | Which connector ingest events start a run. Object Ingested: the object is in the catalog (the default). Object Ingest Started: the first part of a multipart upload registered it, before the upload completes; pair it with Wait for Ingest. Object Ingest Completed: that upload completed. Select Started and Ingested together to start once per object, as early as possible. |
| `decodable_from_start` | Decodable From Start | `select` | config | `any` |  | For Object Ingest Started: whether the upload can be decoded from its first part (an MP4/MOV with its index before the media, MPEG-TS, Matroska). Only: start just for those, e.g. a streaming transcode. Exclude: never for those, so a pipeline can step aside for one that streams them. Any: no filter. Events without the flag (every other ingest event) pass Exclude and fail Only. |
| `connectors` | Connectors | `multiselect` | config | `[]` |  | Filter by specific connectors. Leave empty for any connector. |
| `asset_types` | Asset Types | `multiselect` | config | `[]` |  | Filter by asset type. Leave empty for any type. |
| `asset_sub_types` | Asset Sub-Types | `multiselect` | config | `[]` |  | Filter by sub-type within the selected asset types. Leave empty for all. |
| `exclude_asset_sub_types` | Exclude Sub-Types | `multiselect` | config | `[]` |  | Sub-types (within the selected asset types) this trigger must NOT fire for. Lets one pipeline claim a format — e.g. the RED pipeline takes video/r3d while the default video pipeline excludes it — instead of both running on every clip. Leave empty to exclude nothing. |
| `versions` | Run On | `select` | config | `all` |  | Every version: run each time an object is ingested, including each new version of an object already in the catalog, so outputs always describe the current bytes. First version only: run when an object first becomes an asset, and not again when it changes (for expensive pipelines whose results do not depend on content changes). |
| `include_multi_component` | Include Multi-Component Packages | `boolean` | config | `true` |  | Also trigger for multi-component asset families (IMF packages, sidecars). When enabled, triggers on the package root ingest, not each individual component. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Triggers the pipeline when a connector ingests an asset, or when a multipart |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
