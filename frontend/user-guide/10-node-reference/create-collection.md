# Create Collection

`create-collection` · latest **1.0.0** · runs as `lambda`

> Creates a collection, with an optional parent, type and metadata.

Creates a collection (`POST /v1/collections`).

The API has no idempotency key, so a retried create makes a second collection. This node therefore does not retry. With **If One Exists** set to *Reuse it*, it first looks for a collection of the same name under the same parent and returns that one. The lookup reads the search index, which can lag a create by a second or more, so it protects a rerun, not two creates in the same moment.

With **Owner** empty, the collection belongs to whoever the step acts as: the person, the run-as team, or, for a pipeline acting as itself, the tenant, shared with everyone as editor so the pipeline's next step can reach it. A pipeline acting as itself cannot create a collection when tenant-wide sharing is turned off.

**Metadata and the collection type.** The Collections service checks metadata against the collection's type. The built-in *default* type declares no metadata fields, so a step that gives Metadata with the default Type fails with `METADATA_VALIDATION_FAILED`. Set **Type** to one that declares the fields.

### Who the step acts as

The step reaches the collections its actor can, decided for every call:

| When | The step acts as | It reaches |
|---|---|---|
| A signed-in person started the run (a manual run, a run from the bin, a Re-run, a test) | That person | What that person can |
| Nobody started it, and the pipeline has a **Run as** user | That user | What that user can |
| Nobody started it, and the pipeline has a **Run as** team | That team, as a member | What the team owns or is shared |
| Otherwise | The pipeline itself | Collections shared with everyone, to read, change and delete |

A collection the actor cannot reach is refused the same way as one that does not exist: the
step fails with "You don't have access to this resource, or it doesn't exist" (HTTP 403 from the
API's authorizer, 404 from the service itself). The
actor's access is read at the time of the call, so access that was removed stops working in
runs already in flight. A person who is a tenant admin does not pass that on: the step
reaches what they own or are shared, not every collection.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `upstream_result` |  | Output from the upstream node. May carry collection_id, items or rows the Source Path parameters read. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `collection` |  | The collection, plus collection_id, name, version and created (false when an existing one was reused). |
| `failure` |  | Structured NodeError when the Collections API refuses the call or is unreachable. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `name` | Name | `text` | either |  |  | The collection's name (1-255 characters). Empty reads Name Source Path. |
| `nameSourcePath` | Name Source Path | `text` | config |  |  | Dot-path into the upstream output to the name, read when Name is empty. |
| `description` | Description | `textarea` | config |  |  | Free text shown with the collection. |
| `parentId` | Parent | `text` | either |  |  | Create it inside this collection. Empty makes a top-level collection. |
| `typeId` | Type | `text` | config | `default` |  | The collection type. Empty uses the default type. |
| `metadata` | Metadata | `json` | config |  |  | Metadata the type's schema accepts, as a JSON object. |
| `owner` | Owner | `json` | config |  |  | {kind: user \| team \| tenant, id}. Empty makes whoever the step acts as the owner (the tenant, for a pipeline acting as itself). |
| `onExisting` | If One Exists | `select` | config | `create` |  | What to do when a collection of this name already sits under the same parent. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-12-14 | feature | Initial release. Creates a collection, with an optional parent, type, owner and metadata. |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
