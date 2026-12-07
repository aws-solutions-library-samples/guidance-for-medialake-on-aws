# Presign URL

`presign-url` · latest **1.0.0** · runs as `lambda`

> Mints a short-lived, anonymously fetchable HTTPS URL for one of an asset's representations, so a downstream step can hand real bytes to a consumer that has no Media Lake credentials — an external…

Mints a short-lived, anonymously fetchable HTTPS URL for one of an asset's representations, so a downstream step can hand real bytes to a consumer that has no Media Lake credentials — an external model provider, a webhook, a partner delivery or an email link. Media-type agnostic: 'viewing_proxy' is the purpose both the default audio and default video pipelines register their proxy under, so one configuration serves an audio asset's MP3 proxy and a video asset's MP4 proxy (audio track included) with no branching. The Asset Service resolver still owns representation selection, authorization and storage-status checks; this node signs the object the resolver picked, which is what forces the presigned delivery plane — a managed origin otherwise resolves to a CloudFront URL that only works with the caller's tenant media cookie and is therefore useless to an external API. The returned URL is a bearer credential: it is kept out of logs and node metadata, and 'expiresIn' should be the shortest window the consumer needs.

It can pin a trigger-observed representation id and version, including an immutable superseded snapshot, so consumers never substitute a newer current generation.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `upstream_result` |  | Output from the upstream node or the trigger. Supplies asset_id when 'assetId' is not configured (inputs.data.detail.asset_id, then inputs.data.asset_id). |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `presigned` |  | Carries output.url (the fetchable HTTPS URL), output.expires_at / output.expires_in, output.uri / output.bucket / output.key for the signed object, plus output.asset_id, output.representation_id, output.version_id, output.content_hash and output.derived_from ({representation_id, asset_id?}) for the copy that was signed, output.purpose (the purpose that actually resolved, which may be a fallback), output.media_kind ('audio' \| 'video' \| 'image' \| 'caption' \| 'document' \| 'other'), output.content_type and output.content_length. Downstream steps reference {{nodes.<alias>.output.url}}; a representation-register step references {{nodes.<alias>.output.representation_id}} as its derivedFromRepresentationId. |
| `failure` |  | Emitted when the asset id cannot be resolved, no representation serves the requested purpose, the object is missing or still in Glacier, or signing fails. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `assetId` | Asset ID | `text` | config | `` |  | The asset to sign a representation of. Supports {{nodes.*}} / {{assets.*}} expressions. If blank, falls back to inputs.data.detail.asset_id then inputs.data.asset_id. |
| `representationId` | Pinned representation id | `text` | config | `` |  | Optional exact representation from an asset-conditions trigger, for example {{nodes.asset_ready.output.conditions.transcript.representationId}}. Supply together with representationVersionId; the resolver will not substitute current content. |
| `representationVersionId` | Pinned representation version | `text` | config | `` |  | Optional exact version id from the same trigger condition, for example {{nodes.asset_ready.output.conditions.transcript.versionId}}. Supply together with representationId. |
| `purpose` | Representation | `select` | config | `proxy/viewing` |  | Which representation of the asset to sign, chosen by purpose. The Asset Service resolver picks the highest-version active representation serving this purpose. The default 'proxy/viewing' is what both the default audio pipeline and the default video pipeline register their proxy under, so it resolves an MP3 listening proxy on an audio asset and an MP4 viewing proxy (audio track included) on a video asset. Ignored when 'sourceUri' is set. 'source/original' is only eligible when explicitly requested. |
| `fallbackPurposes` | Acceptable Fallbacks | `multiselect` | config | `[]` |  | Further purposes that are acceptable when the primary purpose has no available representation — e.g. an asset ingested before its proxy pipeline ran can still fall back to its mezzanine or original. Tried IN THE ORDER LISTED, after the primary purpose: put the copy you would rather have first. Leave empty to require the primary purpose exactly. For a speech pipeline that needs full fidelity on both audio and video assets, source/original + [master/mezzanine, proxy/viewing] prefers the master and degrades to the proxy. Beware that reaching 'source/original' can mean signing a very large mastering file. |
| `requireMediaKind` | Require Media Kind | `select` | config | `any` |  | Reject the resolved object unless its Content-Type matches, so a misconfigured pipeline fails here instead of sending a thumbnail to a transcriber. 'Audio or video' is the setting for audio analysis — it accepts an audio proxy AND a video proxy whose container carries the audio track. This classifies the CONTAINER from Content-Type; it cannot prove a video actually has an audio stream, so probe upstream when that must be guaranteed. Any value other than 'any' forces the existence check on, since the Content-Type comes from it. |
| `sourceUri` | Source URI (override) | `text` | config | `` |  | Explicit s3:// URI to sign, bypassing representation resolution entirely. Use for bytes an upstream node just produced that are not yet registered as a representation, e.g. {{nodes.audio_proxy.output.proxy.uri}}. Takes precedence over 'purpose'. |
| `expiresIn` | Expires In (seconds) | `number (integer)` | config | `3600` |  | How long the URL stays valid. Keep it to the shortest window the consumer needs — the URL is a bearer credential. The effective lifetime is the shorter of this value and the remaining lifetime of the pipeline role's session credentials, so windows beyond a few hours are not dependable. |
| `responseContentType` | Response Content-Type | `text` | config | `` |  | Overrides the Content-Type S3 returns when the URL is fetched. Set this when a consumer sniffs the header and the stored object's type is wrong or missing (e.g. force 'audio/mpeg' for an MP3 proxy stored as application/octet-stream). |
| `verifyExists` | Verify Object Exists | `boolean` | config | `true` |  | HEAD the object before signing so a missing or archived object fails here with a clear error, instead of handing out a URL that 403s inside a third party. Also populates output.content_type and output.content_length. Turn off only to save a round trip when the caller has already verified the object. |
| `failOnMissing` | Fail On Missing | `boolean` | config | `true` |  | When on (default), an unresolvable representation or a missing object fails the node. When off, the node reports status 'skipped' with a reason and no URL, so an optional enrichment branch does not break the run. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Mints a short-lived, anonymously fetchable HTTPS URL for one of an asset's |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
