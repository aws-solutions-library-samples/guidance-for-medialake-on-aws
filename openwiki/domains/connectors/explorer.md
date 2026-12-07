---
type: Domain Topic
title: Connector Explorer and Debug Console
description: How operators browse a connected bucket, see whether an object registered, edit a connector's prefix lists, and trace one object's ingestion or the Worker's recent invocations.
status: draft
owners:
- media-platform
sources:
- id: manage-explorer
  title: backend/src/connectors/api/routes/manage_explorer.py
  resource: ../../../backend/src/connectors/api/routes/manage_explorer.py
- id: explorer-gateway
  title: backend/src/connectors/api/explorer_gateway.py
  resource: ../../../backend/src/connectors/api/explorer_gateway.py
- id: explorer-domain
  title: backend/src/connectors/domain/explorer.py
  resource: ../../../backend/src/connectors/domain/explorer.py
- id: prefix-scope
  title: backend/src/connectors/domain/prefix_scope.py
  resource: ../../../backend/src/connectors/domain/prefix_scope.py
- id: debug-console
  title: backend/src/connectors/api/routes/debug_console.py
  resource: ../../../backend/src/connectors/api/routes/debug_console.py
- id: trace
  title: backend/src/connectors/domain/trace.py
  resource: ../../../backend/src/connectors/domain/trace.py
- id: invocations-domain
  title: backend/src/connectors/domain/invocations.py
  resource: ../../../backend/src/connectors/domain/invocations.py
- id: invocations-gateway
  title: backend/src/connectors/api/invocations_gateway.py
  resource: ../../../backend/src/connectors/api/invocations_gateway.py
- id: connectors-service-stack
  title: infra/stacks/connector_service_stack.py
  resource: ../../../infra/stacks/connector_service_stack.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
---

# Connector Explorer and Debug Console

## Overview

The Explorer lets an operator browse the bucket a connector watches and see, for each object,
whether it became an asset. The Debug Console answers why one object did or did not register,
and shows what the Worker did recently. Both are read paths over a connector's evidence: the
bucket, the connector's prefix lists, its Human Review items, the Assets service's by-location
lookup, and the Worker's structured log lines. Neither returns credentials.

## Rules and behaviour

### Browsing

`GET /connectors/{connectorId}/explorer/objects` lists one level of the bucket with the
delimiter `/`. Query parameters:

| Parameter | Rule |
|---|---|
| `prefix` | Optional, empty for the bucket root. It must not start with `/`, contain `//` or `..`, or contain a control character; otherwise `400 Invalid prefix`. |
| `token` | The continuation token returned as `nextToken`. |
| `mode` | `folders` returns only folders. |
| `limit` | 1 to 1,000, default 200. A value that is not a number is treated as 200. |
| `search` | Keeps the folders and objects of the loaded page whose key contains the text, ignoring case. |

The response has `prefix`, `folders` (each with `prefix` and `name`), `objects` (each with `key`,
`name`, `size`, `storageClass`, `lastModified` and `etag`), `nextToken` and `hasMore`. A key equal
to the browsed prefix, an empty folder marker, is not listed. A bucket or permission error
answers `400 Unable to list bucket contents`.

A same-account connector is read with the API's own role. A connector with `iam_role_arn` is read
with that role, assumed for 900 seconds with the connector's external id under the session name
`ml-explorer`, and every assume is logged. The browse is not limited to the connector's prefix.

### Registration status

`GET /connectors/{connectorId}/explorer/registration?storageUri=` resolves one object lazily, per
row. `storageUri` is required. The route decides in this order:

1. The object must be in the connector's bucket and under its base prefix; otherwise the status
   is `outside_root`.
2. A live asset at the location gives `registered`, `no_op` (known and unchanged) or
   `duplicate_review` (held), with the asset id except for a held candidate.
3. A Human Review item whose `storage_uri` matches gives `failed`, with its `errorCode` and
   `reason`. The route looks through the connector's 200 most recent items.
4. A prefix filter that rejects the key gives `prefix_excluded`.
5. Anything else is `pending`.

The by-location lookup is `GET` `/assets/by-location?rootId={connectorId}&key=`, signed as
`connectors-service` with the tenant header and a five-second timeout. It runs only for an object
in the connector's bucket, an allowed scheme (`s3` or `s3a`), no Human Review item and no prefix
rejection, and it returns nothing on any failure, so a lookup failure reads as `pending`. The
API evaluates the key filter with a mirror of the Worker's matching rules: an object is
ingested when its key matches an `include` pattern, or `include` is empty, and matches no
`exclude` pattern. A pattern without `*`, `?` or `[` is a key prefix. A pattern with them is a
case-sensitive glob. Blank patterns are ignored, so the status agrees with what the Worker does.

### Prefix lists

`PATCH /connectors/{connectorId}/explorer/prefixes` adds or removes one pattern of the connector's
key filter, the `prefixFilter` setting. The body has `action` (`add` or `remove`), `prefix` (at
most 1,024 characters, the same syntax rules as browsing) and `list` (`include` or `exclude`;
default `include`). The route validates the new settings against the declaration and pushes them
to the Worker as `CONNECTOR_CONFIG` before it records them, as a settings update does. A push
that fails answers `502 WORKER_UPDATE_FAILED` and records nothing. An invalid filter answers
`400 INVALID_CONFIG`, and a connector that predates declared settings answers `400`. The change
is one transaction with `ConnectorUpdated`, conditioned on `config_rev`. The response carries the
whole `prefixFilter`.

### Creating folders

`POST /connectors/{connectorId}/explorer/folders` writes a zero-byte object whose key is the
requested prefix with a trailing `/`, and answers `{connectorId, prefix, created: true}`. The
write needs `s3:PutObject` on the bucket. The API's own role has no such grant, so a folder
can be created only for a connector with an assumed role that permits the write. A refusal
answers `400 Unable to create folder`.

### Object trace

`GET /connectors/{connectorId}/debug/trace?storageUri=` assembles one object's ingestion path
from typed evidence. It never shows raw events or credentials (`noSecrets` is always true). The
steps, in order, are `received`, `prefix_check`, `classified`, `asset_decision` and `outcome`.
Each has a status of `ok`, `failed`, `skipped`, `held` or `pending`, and a detail text, an error
code and a retryability when it failed. The decisive step is the anchor: the failed step, or the
outcome.

The evidence has this precedence: a prefix rejection short-circuits and skips the later steps;
else a Human Review item makes the object failed, at `classified` for a classification failure
and `asset_decision` otherwise; else an asset at the location gives the decision and the asset
id. The route looks up the asset only when there is no Human Review item and no prefix
rejection. The outcome is one of:

| Outcome | Meaning |
|---|---|
| `became_an_asset` | A decision of `new_asset`, `new_version`, `reconcile` or `derivative`, or a resulting asset. |
| `idempotent` | A `no_op`: the object is known and unchanged. |
| `held` | A candidate pending duplicate review. |
| `not_an_asset_by_design` | The prefix rejected it, or a decision of `prevented`, `duplicate_prevented` or `prefix_rejected`. |
| `failed` | The object has an error code. |
| `pending` | No evidence yet. |

The response carries `connectorId`, `storageUri`, `outcome`, `anchorStage`, `noSecrets`,
`resultingAssetId` and `steps`.

### Invocation stream

`GET /connectors/{connectorId}/debug/invocations` returns the Worker's recent per-object
invocations, read from the `worker.invocation` log lines of the connector's Worker with a
CloudWatch Logs Insights query. Query parameters: `window` (`1h`, `6h`, `24h` or `7d`; default
`24h`), `outcome`, `origin`, `errorClass`, `q` (a case-insensitive substring of the object key)
and `limit` (1 to 1,000, default 200). The query reads the newest `limit` lines, and the filters
then apply to them. Failures sort first, then the newest. Each entry has `timestamp`,
`objectKey`, `origin`, `outcome` (`ingested`, `skipped`, `deferred` or `failed`), `errorCode`,
`errorClass`, `retryability` and `durationMs`. The route waits at most three seconds for the
query and returns an empty list when the log group does not exist, the query fails or the query
is still running.

## Interfaces

- Routes: the `/explorer/*` and `/debug/*` routes in [API](api.md). Reads need `connectors:read`;
  the prefix and folder routes need `connectors:update`.
- Events: a prefix change records `ConnectorUpdated`. See [events](events.md).
- Records: the connector's `config`, including its `prefixFilter`, and Human Review items.

## Errors

| Condition | Status |
|---|---|
| Connector not found for the tenant | 404 |
| Invalid prefix or folder path | 400 |
| `storageUri` missing | 400 |
| The bucket cannot be listed, or the folder cannot be written | 400 |
| The connector changed after the route read it | 409 |

## Limits

| Limit | Value |
|---|---|
| Browse page size | 1 to 1,000, default 200 |
| Assumed-role session | 900 seconds |
| By-location lookup timeout | 5 seconds |
| Human Review items searched per lookup | 200 |
| Invocation lines per query | 1,000 |
| Invocation query wait | 3 seconds |

## Related

- [Overview](overview.md)
- [Ingest](ingest.md)
- [Health and monitoring](health.md)
- [Assets ingest](../assets/ingest.md)
