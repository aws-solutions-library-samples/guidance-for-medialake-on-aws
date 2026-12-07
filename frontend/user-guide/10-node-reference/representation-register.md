# Representation Register

`representation-register` · latest **1.0.0** · runs as `lambda`

> Registers or reclassifies representations and can emit independent bounded embedded metadata for the exact version after create, reaffirm, or supersede.

Registers or reclassifies asset representations. In `promote` mode it adds or removes purposes without uploading bytes. In `derive` mode it registers upstream managed components with deterministic identity and exact lineage.

It can publish an independent bounded `EmbeddedMetadataExtracted` standards block after a successful create, reaffirm, or supersede. It prevalidates the event contract, supports version-qualified source lineage, and can require lifecycle-pending tags to clear before managed output registration succeeds. The event targets the exact representation version returned by the Asset Service; embedded metadata is not implicitly copied from the representation technical block.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `upstream_result` |  | Output from the upstream node. Must carry the resolved assetId (via config pre-flight or literal value). |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `representation` |  | The reclassified (promote) or newly registered (derive) representation reference: representation_id, purposes, version, and for derive the outcome ('created' \| 'reaffirmed' \| 'superseded'), superseded_from (previous version when superseded) and derived_from_representation_id. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `mode` | Operation | `select` | config |  |  | Re-tag the existing source file, or register a new derived file. |
| `assetId` | Source asset | `text` | config |  |  | Asset to operate on. Defaults to the workflow's source, e.g. {{nodes.source_media_info.output.asset_id}}. |
| `addPurposes` | Representation type(s) | `representation_type` | config |  |  | Role(s) to add to the source representation (e.g. viewing_proxy). |
| `removePurposes` | Remove type(s) | `multiselect` | config |  |  | Optional role(s) to remove from the source representation. |
| `technicalOverride` | Technical override | `json` | config |  |  | Optional updated technical metadata for the source representation. |
| `outputPurposes` | Representation type(s) | `representation_type` | config |  |  | Role(s) for the new derived representation (e.g. editing_proxy, master). |
| `outputRepresentationId` | Representation id (deterministic) | `text` | config | `` |  | The id the producer derived for this representation (e.g. {{nodes.audio_normalize.output.representation_id}}). When set, the catalog registers under exactly this id: a re-run with identical bytes is 'reaffirmed', changed bytes 'supersede' the previous version, and nothing is duplicated. Leave empty to let the catalog mint an id (every run then creates a new representation). |
| `derivedFromRepresentationId` | Derived from representation | `text` | config | `` |  | The exact upstream representation these bytes were made from — normally {{nodes.<presign>.output.representation_id}}, so lineage names what was actually read rather than whatever 'source/original' resolves to later. Leave empty to fall back to resolving the asset's source/original. |
| `derivedFromRepresentationVersionId` | Derived from version | `text` | config | `` |  | The exact upstream representation version that produced these bytes, normally {{nodes.<presign>.output.version_id}}. It is stored with derivedFrom so superseded lineage stays generation-qualified; absent, the version the run was pinned to is used. |
| `outputStructure` | Output structure | `text` | config | `single_file` |  | Layout hint, e.g. single_file or adaptive_manifest. |
| `outputTechnical` | Output technical metadata | `json` | config |  |  | Technical metadata for the new representation, e.g. {"codec":"H264"}. |
| `outputComponents` | Output components | `json` | config |  |  | List of component files produced upstream. |
| `outputSizeBytes` | Output size (bytes) | `text` | config |  |  | Total essence size in bytes for the new representation, normally a reference to whatever the producer measured, e.g. {{nodes.s3_copy.output.technical.file_size_bytes}}. Omitted, the representation records no size and the asset's total storage cannot be summed. |
| `requirePendingTagClear` | Require durable managed output | `boolean` | config | `false` |  | Require every managed S3 component to leave lifecycle-pending state after registration. A tag-clear failure raises a retryable node error; retry reaffirms deterministic registration and retries the clear. Disabled by default for older callers. |
| `embedStandard` | Embedded metadata standard | `text` | config | `` |  | Optional standard name for an EmbeddedMetadataExtracted event emitted after a successful derive registration. |
| `embeddedMetadata` | Embedded metadata | `json` | config |  |  | Independent bounded standards payload. It is not implicitly copied from outputTechnical and may be a whole-output reference. |
| `embeddedMetadataSourcePath` | Embedded metadata source path | `text` | config | `` |  | Optional dot path in the upstream output used when embeddedMetadata is unset. |
| `statusOverride` | Status Override | `text` | config |  |  | Status override (promote mode) |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Registers or reclassifies representations and can emit independent bounded |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
