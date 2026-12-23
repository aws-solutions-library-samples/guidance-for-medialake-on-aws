# Find Assets

`find-assets` · latest **1.0.0** · runs as `lambda`

Looks assets up by checksum, storage location or identifier.

> Looks up assets by content checksum, storage location or identifier and returns the ones the asset service holds. A value nothing matches is listed as missing, never guessed.

Asks the asset service which asset holds a checksum, sits at a storage location, or carries an
identifier. It returns what the service answers and nothing else: a value that matches nothing is
listed under `missing`, never guessed.

Checksum lookups use `CRC64NVME`, the only algorithm the service accepts, and return the first
asset the service holds for each value. A location is a storage root id and an object key. An
identifier is a scope and values; one value can match several assets, and all of them are returned.
A list of N values is N lookups.

The checksum and location routes name the representation that holds the bytes, so `items` carries
its `representation_id`. A location held by a quarantined duplicate has no asset yet: it is listed
under `pending_review` with the candidate id. The step leaves by `found` when at least one asset
was found, otherwise by `not_found`. `fail_when_missing` fails the step instead when any lookup
(a pending review counts) resolves to no asset. An unknown storage root fails the step.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | Upstream output. Only read when a lookup value is a reference to it. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `found` |  | At least one lookup resolved to an asset. |
| `not_found` |  | No lookup resolved to an asset. Lists what was missing or pending review. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `mode` | Look Up By | `select` | config | `checksum` | Look up by checksum, storage location or identifier. | What the lookup values are: content checksums, a storage location or identifiers. |
| `algorithm` | Checksum Algorithm | `select` | config | `CRC64NVME` | The service accepts CRC64NVME only. | The checksum algorithm. The asset service accepts CRC64NVME only. |
| `checksums` | Checksums | `array` | either |  | One or more checksum values. Each one is a lookup. | One or more checksum values. Each value is one lookup. A text value is split on new lines. |
| `root_id` | Storage Root | `text` | config |  | The id of the storage root that holds the object. | The id of the storage root (connector) that holds the object. |
| `key` | Object Key | `text` | config |  | The object key in the root, matched byte for byte. | The object key inside the storage root, matched byte for byte. |
| `identifier_scope` | Identifier Scope | `text` | config |  | The identifier scope to search. | The identifier scope to search, such as a reel name scheme. |
| `identifiers` | Identifier Values | `array` | either |  | One or more identifier values. Each one is a lookup. | One or more identifier values. Each value is one lookup. A text value is split on new lines. |
| `fail_when_missing` | Fail When Missing | `boolean` | config | `false` | Fail the step when any lookup finds no asset. | Fail the step when any lookup finds no asset, including a location held by a duplicate under review. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-12-21 | feature | Initial release. Finds assets by checksum, location or identifier. |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
