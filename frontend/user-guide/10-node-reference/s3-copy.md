# S3 Copy

`s3-copy` · latest **1.0.0** · runs as `lambda`

> Copies an upstream S3 object — or, in prefix mode, every object under an S3 prefix (e.g. a frame sequence plus its WebVTT scrub index) — into the managed Derived bucket and emits ready-to-register…

Copies an upstream S3 object — or, in prefix mode, every object under an S3 prefix (e.g. a frame sequence plus its WebVTT scrub index) — into the managed Derived bucket and emits ready-to-register managed components. Prefix mode preserves relative keys under the destination, so a WebVTT track's prefix-relative cue URLs stay resolvable after the copy, and orders the synthesized components VTT-first so the resolver's primary component is the playable track. Object mode also takes destFilename, componentKind (video|audio|image), componentFormat, and technicalRef, so non-proxy artifacts like the full-length audio stem can be copied and registered under their own name and media kind.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `upstream_result` |  | Output carrying the source S3 location (uri or bucket/key) + assetId. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `copied` |  | The destination managed location + ready-to-register components (origin=managed). |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `assetId` | Asset ID | `text` | config |  |  | Asset the copied object belongs to (for the derived key). |
| `sourceUri` | Source URI | `text` | config |  |  | s3://bucket/key of the object to copy — or s3://bucket/prefix/ of the object set in prefix mode. |
| `copyMode` | Copy Mode | `select` | config | `object` |  | 'object' copies the single source object; 'prefix' copies every object under the source prefix, preserving relative keys. |
| `destinationPlane` | Destination | `select` | config | `managed` |  |  |
| `representationId` | Representation ID | `text` | config |  |  | Optional rep id for the derived key; generated if absent. |
| `contentType` | Content-Type | `text` | config | `video/mp4` |  | Content-Type for object mode. Prefix mode infers per-object Content-Types from extensions. |
| `destFilename` | Destination Filename | `text` | config |  |  | Filename for the copied object inside the representation prefix. Leave blank for proxy.<ext>, where the extension follows Content-Type (image/jpeg -> proxy.jpg). Name it for what it is — 'poster.jpg' beats 'proxy.jpg'. Consumers key on this extension, so it must match the bytes. |
| `componentKind` | Component Kind | `select` | config |  |  | Media kind of the registered component. Leave blank to infer it from Content-Type — that is the accurate default. Set it only to be explicit; a value that contradicts Content-Type or the filename extension is rejected. |
| `componentFormat` | Component Format | `text` | config | `mp4` |  | Format of the registered component (defaults to mp4). |
| `technicalRef` | Technical Reference | `text` | config | `` |  | Optional {{nodes.<alias>.output.<path>}} reference selecting which upstream field to forward as technical metadata. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Copies an upstream S3 object — or, in prefix mode, every object under an S3 |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
