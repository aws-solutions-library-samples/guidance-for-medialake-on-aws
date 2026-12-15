---
type: Domain Topic
title: Connector Worker versions and version retention
description: How Worker versions are built, published, upgraded and rolled back, and how a connector decides how many source versions of each asset the catalog keeps.
status: draft
owners:
- media-platform
sources:
- id: manage-versions
  title: backend/src/connectors/api/routes/manage_versions.py
  resource: ../../../backend/src/connectors/api/routes/manage_versions.py
- id: repository
  title: backend/src/connectors/api/repository.py
  resource: ../../../backend/src/connectors/api/repository.py
- id: models
  title: backend/src/connectors/api/models.py
  resource: ../../../backend/src/connectors/api/models.py
- id: version-retention
  title: backend/src/connectors/domain/version_retention.py
  resource: ../../../backend/src/connectors/domain/version_retention.py
- id: connector-build-project
  title: infra/constructs/domain/connector_build_project.py
  resource: ../../../infra/constructs/domain/connector_build_project.py
- id: connector-versioning
  title: infra/constructs/domain/connector_versioning.py
  resource: ../../../infra/constructs/domain/connector_versioning.py
- id: authoring
  title: extensions/connectors/AUTHORING.md
  resource: ../../../extensions/connectors/AUTHORING.md
- id: deploy-config-models
  title: infra/config/models/yaml_models.py
  resource: ../../../infra/config/models/yaml_models.py
- id: liveness-probe
  title: backend/src/connectors/workers/liveness_probe/handler.py
  resource: ../../../backend/src/connectors/workers/liveness_probe/handler.py
---

# Connector Worker versions and version retention

## Overview

Two kinds of version appear in the Connectors service. A **Worker version** is a published
package of Worker code, such as `s3#1.0.0`. A connector runs one and can move to another. A
**source version** is one S3 object version of an asset's source representation. Each connector
decides how many of them the Assets catalog keeps.

## Rules and behaviour

### Version catalog

Every published Worker version is one item in the version catalog table. The item key is `VERSION`
with the sort key `{connectorType}#{semver}`, and `GSI1` lists a type's versions by release day.
An item records the artifact (`s3_bucket`, `s3_key`, `s3_location`, `s3_hash`), the release date,
release notes, change kind (`feature`, `fix`, `dependency-bump` or `breaking`), the `breaking`
flag, `status` (`available` or `deprecated`), the connector template and a deployment count.
A published version is immutable: the write is conditional on the sort key not existing.

The connector build stack builds each version directory under `extensions/connectors/{type}/`
in CodeBuild. It zips the Worker source, uploads the zip to
`connectors/{type}/{version}/{hash}/handler.zip` in the `artifacts` bucket, and writes the
catalog item. The release date, notes, change kind and `breaking` flag come from the version's
`release.yaml`, and the build fails without that file. The directory name must equal the
`version` in `template.yaml`. See `extensions/connectors/AUTHORING.md`.

"Latest" means the highest semantic version of the type, not the most recently built, because
several versions can be released on one day. Every provisioning and upgrade without a target
reads the type's versions and selects the maximum by parsed `major.minor.patch`.

### Publishing

`POST /connectors/versions` publishes a version without a build. It needs `connectors:update`
and a body with `connectorType` (default `s3`), `version` (`X.Y.Z`), `releasedAt` (`YYYY-MM-DD`,
required), `s3Bucket`, and optionally `s3Key`, `s3Hash`, `s3Location`, `releaseNotes`, `breaking`,
`changeKind` and `template`. Without `s3Key`, the key is
`connectors/{type}/{version}/handler.zip`. A version that already exists answers
`409 VERSION_ALREADY_PUBLISHED`. Success publishes `ConnectorVersionPublished` and answers `201`.

### Version status

`GET /connectors/{connectorId}/version-status` returns the connector's current version, the
latest available version, `canUpgrade` (the latest differs from the current),
`breakingChange` (the latest major version is higher than the current one) and
`previousVersions`, most recent first. A connector with no deployed version answers `400`.
A type with no catalog entry answers `404`. A stored version string that does not match
`{type}#{X.Y.Z}` answers `500 INVALID_VERSION_FORMAT`.

### Upgrade and rollback

`POST /connectors/{connectorId}/upgrade` moves a connector to `targetVersion`, which may be
`1.1.0` or `s3#1.1.0`, or to the latest version when it is omitted. The route refuses a target of
another type and a target the connector already runs with `400`, a target missing from the
catalog with `404`, and a connector with no Worker with `409 CONNECTOR_NOT_PROVISIONED`.

The route refuses a version whose status is `deprecated` with `400`. It then validates the
connector's settings against the declaration of the target version, before anything changes. A
target that declares no settings answers `409 UNDECLARED_VERSION`. Settings the target's
declaration rejects answer `400 INVALID_CONFIG`. Settings that would exceed the Worker's
environment budget are refused the same way.

The route then:

1. re-applies the connector role's current policy and boundary, so a grant added since the role
   was created reaches the existing Worker, and a refusal answers `500 ROLE_POLICY_REFRESH_FAILED`
   before anything changes;
2. updates the function's code from the catalog artifact and waits until the update finishes;
3. sets `DEPLOYED_VERSION` and `CONNECTOR_CONFIG` in the function's environment, brings the
   environment onto the SDK retry policy, and waits again. The environment is built and checked
   before the code changes, so a Worker never runs new code on old settings;
4. records `deployed_version`, `version_deployed_at` and `version_deployed_by`, appends the
   previous version to the connector's `previous_versions`, and increments the version's
   deployment count;
5. publishes `ConnectorVersionUpgraded` and answers with the previous and new version.

S3 `1.1.0` is published beside `1.0.0` and reorganises the Worker into modules with the same
settings, capabilities and resource names; see [Connector ingest](ingest.md). An upgrade from
`1.0.0` therefore changes only the function's code and the `DEPLOYED_VERSION` marker. It creates,
renames and deletes no resource, and it leaves the stored settings as they are. A rollback to
`1.0.0` is the same in reverse.

A failure in step 2 or 3 answers `500 LAMBDA_UPDATE_FAILED` and records nothing. When the
validated settings differ from the stored ones, for example because the target declares a
new default, the route also records them.

`POST /connectors/{connectorId}/rollback` deploys the most recent entry of `previous_versions`
the same way, without the policy refresh, and with the same settings validation and the same
deprecated-version refusal. It answers `400` when there is no previous version
and `404` when that version is missing from the catalog. The version being left is appended to
`previous_versions`, so a second rollback returns to it. The route publishes
`ConnectorVersionRolledBack`. Upgrade and rollback need `connectors:update`.

### TAMS 1.1.0

TAMS 1.1.0 (`extensions/connectors/tams/1.1.0`) is a refactor of 1.0.0. It has the same
settings, capabilities, immutable settings, environment and resource names, so a connector moves
with the upgrade and rollback routes above and nothing is created, renamed or deleted. What
changed inside the Worker:

- The Worker's actions (`tick`, `reconcile`, `observe`, `republish`, `list_available_sources`,
  `read_range`, `release`, `check_watchable`, `webhook_activate`, `webhook_deactivate`,
  `webhook_rotate`, `webhook_pause`, `webhook_resume`) run from one table, `ACTION_TABLE` in
  `extensions/connectors/tams/1.1.0/src/handler.py`. An entry says whether the action reads the settings first. An action not in
  the table answers `400 UNKNOWN_ACTION`.
- The Worker is built from one `WorkerInput` (`extensions/connectors/tams/1.1.0/src/worker_input.py`): the connectors table and
  partition, `CONNECTOR_CONFIG`, the platform API, the deployment name, the function, the three
  webhook variables and `EVENT_BUS_NAME`. The environment is read there and nowhere else.
- The template declares `published_events`, the eleven TAMS detail types the role may publish.
  1.0.0 takes the same eleven from the per-type table in `published_events.py`, so the role
  grant is the same on both versions.

The 1.1.0 suite is the 1.0.0 suite with the same tests, plus `extensions/connectors/tams/1.1.0/tests/test_characterisation.py`.
It runs one scripted scenario (observe, tick, reconcile, republish, read, release, the webhook
actions and a hooks batch, with errors) against each version in its own interpreter, with the
store, the platform API, the event bus, Lambda and SQS stubbed, and requires the answers, the
calls and the stored rows to be equal. Backend test `test_tams_version_upgrade.py` moves a
connector from 1.0.0 to 1.1.0 and back through the upgrade and rollback routes.

### Version retention

A connector's `versionRetention` decides how many source versions of each asset the catalog
keeps, the current one included. Derived representations follow their source version. Media Lake
prunes the catalog's history rows and its own derivative bytes only; it never deletes a customer's
S3 objects or object versions.

| Mode | Behaviour |
|---|---|
| `inherit` (default) | Take the deployment default, `asset_versions`. |
| `fixed` | Keep `maxVersions`, 0 to 1,000, where 0 means unlimited. `maxVersions` is required. |
| `match_s3` | Follow the bucket's versioning and lifecycle. |

The deployment default is `asset_versions.default_mode` (`fixed` or `match_s3`, default `fixed`),
`default_max_versions` (default 10, 0 to 1,000) and `match_s3_fallback_max_versions` (default 10,
1 to 1,000). The stack passes them to the API as `ASSET_VERSIONS_DEFAULT_MODE`,
`ASSET_VERSIONS_DEFAULT_MAX` and `ASSET_VERSIONS_MATCH_S3_FALLBACK_MAX`.

Under `match_s3` the service reads the bucket's versioning status and lifecycle rules. Only an
enabled rule whose prefix overlaps the connector's prefix counts.

| Bucket | Kept | `source` |
|---|---|---|
| Versioning not enabled | 1 | `s3_unversioned` |
| A rule with `NewerNoncurrentVersions` N | N + 1 (the smallest of several rules) | `s3_lifecycle` |
| Only rules that expire noncurrent versions by days | The fallback count | `s3_days_fallback` |
| Versioned, no expiry rule | The fallback count | `s3_days_fallback` |
| Configuration unreadable | The fallback count | `s3_unreadable_fallback` |

The fallback count is the connector's own `maxVersions` when it sets one, otherwise the
deployment's `match_s3_fallback_max_versions`.

The result is stored on the connector as `effective_version_retention` with its mode, count,
`source`, `inherited`, the bucket facts it used and `evaluated_at`, and the API returns it. The
count reaches the Assets service in three ways: the Worker's `VERSION_RETENTION` environment
variable, which the Worker sends with every registration; the sync engine, which sends
`maxVersions` to the consumer for history import; and the stored value itself. The policy is
re-evaluated when:

- a connector is created, or its `versionRetention` or prefix changes;
- a sync starts;
- the liveness probe finds a `match_s3` connector whose evaluation is more than 24 hours old,
  at most 20 per run. A cross-account bucket is re-read on the next connector update instead.

A re-evaluation that changes the policy stores it, pushes it into the Worker's environment, and
publishes `ConnectorVersionRetentionChanged` with `previous`, `current` and the `trigger`
(`connector_change`, `sync` or `scheduled`). A failure keeps the previous policy and never blocks
the change that caused it.

## Interfaces

- Routes: `POST /connectors/versions`, `GET /connectors/{connectorId}/version-status`,
  `POST /connectors/{connectorId}/upgrade`, `POST /connectors/{connectorId}/rollback`, in
  [API](api.md).
- Events: `ConnectorVersionPublished`, `ConnectorVersionUpgraded`, `ConnectorVersionRolledBack`
  and `ConnectorVersionRetentionChanged`, in [events](events.md).
- Records: the version catalog, and `deployed_version`, `previous_versions` and
  `effective_version_retention` on the connector.

## Errors

| Code | Status | Condition |
|---|---|---|
| `VERSION_ALREADY_PUBLISHED` | 409 | The version exists in the catalog. |
| `CONNECTOR_NOT_PROVISIONED` | 409 | The connector has no Worker to upgrade or roll back. |
| `ROLE_POLICY_REFRESH_FAILED` | 500 | IAM refused the policy refresh before an upgrade. |
| `LAMBDA_UPDATE_FAILED` | 500 | The code or configuration update failed. |
| `INVALID_VERSION_FORMAT` | 500 | A stored version string is not `{type}#{X.Y.Z}`. |
| `NO_WORKER_VERSION` | 409 | A create finds no version of the type. See [provisioning](provisioning.md). |
| `UNDECLARED_VERSION` | 409 | The target version declares no settings. |
| `INVALID_CONFIG` | 400 | The connector's settings do not satisfy the target version's declaration. |

## Limits

| Limit | Value |
|---|---|
| `maxVersions` | 0 to 1,000 |
| Wait for a function update | 30 attempts, 2 seconds apart |
| `match_s3` re-evaluation | Every 24 hours, 20 connectors per run |

## Related

- [Overview](overview.md)
- [Provisioning](provisioning.md)
- [Sync](sync.md)
- [Ingest](ingest.md)
