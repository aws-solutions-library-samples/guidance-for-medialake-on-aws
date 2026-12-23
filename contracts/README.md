# Media Lake Contracts

Cross-runtime event and error contracts for the pipelines/nodes execution
plane. This library is the single source of truth for:

- **`events/`** — JSON Schema (draft 2020-12) for the lineage-bearing
  EventBridge events, each with a golden fixture in `events/fixtures/`.
- **`errors/`** — the canonical registry of the **exactly six** node error
  classes with retryability and backoff parameters.
- **`consumers.json`** — the registry of every component that consumes these
  contracts, with its conformance command.
- **`tests/`** — conformance suites in both runtimes (Python `jsonschema` 4,
  JS `ajv` 8 / `Ajv2020`).

## Event catalog

| Schema | Detail type | Emitter (`source`) |
|---|---|---|
| `events/node-run-started.schema.json` | `NodeRunStarted` | `media-lake.pipelines` (node middleware) |
| `events/node-run-completed.schema.json` | `NodeRunCompleted` | `media-lake.pipelines` (node middleware) |
| `events/asset-metadata-updated.schema.json` | `AssetMetadataUpdated` | `media-lake.assets` (scope owner) |
| `events/entity-metadata-updated.schema.json` | `EntityMetadataUpdated` | `media-lake.entities` (scope owner) |
| `events/entity-trashed.schema.json` | `EntityTrashed` | `media-lake.entities` |
| `events/entity-restored.schema.json` | `EntityRestored` | `media-lake.entities` |
| `events/entity-purging.schema.json` | `EntityPurging` | `media-lake.entities` |
| `events/entity-purged.schema.json` | `EntityPurged` | `media-lake.entities` |
| `events/entity-merged.schema.json` | `EntityMerged` | `media-lake.entities` |
| `events/metadata-alias-updated.schema.json` | `MetadataAliasUpdated` | scope owner (`media-lake.assets\|entities\|collections`) |
| `events/representation-registered.schema.json` | `RepresentationRegistered` | `media-lake.assets` |
| `events/representation-removed.schema.json` | `RepresentationRemoved` (one representation deleted for good) | `media-lake.assets` |
| `events/content-index-reconciled.schema.json` | `ContentIndexReconciled` (one reconcile run of a per-tenant content index family finished) | `media-lake.indexes` |
| `events/tenant-data-erased.schema.json` | `TenantDataErased` (a domain finished erasing a deleted tenant) | `media-lake.templates`, `media-lake.indexes`, `media-lake.auth`, `media-lake.collections`, `media-lake.tenants`, `media-lake.search` |
| `events/tenant-activated.schema.json` | `TenantActivated` (a provisioning tenant's content indexes are all reconciled) | `media-lake.tenants` |
| `events/block-presentation-updated.schema.json` | `BlockPresentationUpdated` (a block's presentation PATCH, with the previous presentation) | `media-lake.schema` |
| `events/block-settings-updated.schema.json` | `BlockSettingsUpdated` (a block's index flags, loose-blob switch or applies-to changed in place, with the new `publish_seq`) | `media-lake.schema` |
| `events/webhook-received.schema.json` | `WebhookReceived` | `media-lake.webhooks` (ingress) |
| `events/trigger-rejected.schema.json` | `TriggerRejected` | `media-lake.pipelines` (trigger worker) |
| `events/resource-renamed.schema.json` | `ResourceRenamed` | every owner service, from its DynamoDB stream (`shared_utilities.name_history`) |
| `events/resource-deleted.schema.json` | `ResourceDeleted` | every owner service, from its DynamoDB stream (tombstone row) |
| `events/relationship-updated.schema.json` | `RelationshipUpdated` (an open-identity link's description rewritten in place) | `media-lake.entities` |
| `events/face-purge-requested.schema.json` | `FacePurgeRequested` (a tenant's face switch left `persistent`) | `media-lake.entities` |
| `events/collection-created.schema.json` | `CollectionCreated` | `media-lake.collections` |
| `events/collection-updated.schema.json` | `CollectionUpdated` | `media-lake.collections` |
| `events/collection-moved.schema.json` | `CollectionMoved` | `media-lake.collections` |
| `events/collection-deleted.schema.json` | `CollectionDeleted` | `media-lake.collections` |
| `events/collection-recovered.schema.json` | `CollectionRecovered` | `media-lake.collections` |
| `events/collection-purged.schema.json` | `CollectionPurged` | `media-lake.collections` |
| `events/collection-access-changed.schema.json` | `CollectionAccessChanged` | `media-lake.collections` |
| `events/collection-granted.schema.json` | `CollectionGranted` | `media-lake.collections` |
| `events/collection-grant-revoked.schema.json` | `CollectionGrantRevoked` | `media-lake.collections` |
| `events/collection-owner-changed.schema.json` | `CollectionOwnerChanged` | `media-lake.collections` |
| `events/collection-item-added.schema.json` | `CollectionItemAdded` | `media-lake.collections` |
| `events/collection-item-removed.schema.json` | `CollectionItemRemoved` | `media-lake.collections` |
| `events/collection-rule-state-changed.schema.json` | `CollectionRuleStateChanged` | `media-lake.collections` |
| `events/saved-match-hit.schema.json` | `SavedMatchHit` | `media-lake.search` |
| `events/saved-match-miss.schema.json` | `SavedMatchMiss` | `media-lake.search` |
| `events/saved-match-backfill-completed.schema.json` | `SavedMatchBackfillCompleted` | `media-lake.search` |
| `events/saved-match-failed.schema.json` | `SavedMatchFailed` | `media-lake.search` |
| `events/document-indexed.schema.json` | `DocumentIndexed` | `media-lake.assets`/`media-lake.entities` |
| `events/document-deleted.schema.json` | `DocumentDeleted` | `media-lake.assets`/`media-lake.entities` |
| `events/entity-deleted.schema.json` | `EntityDeleted` | `media-lake.entities` |
| `events/member-removed.schema.json` | `MemberRemoved` | `media-lake.tenants` |
| `events/user-deleted.schema.json` | `UserDeleted` | `media-lake.users` |
| `events/team-deleted.schema.json` | `TeamDeleted` | `media-lake.teams` |
| `events/identity-proposal-opened.schema.json` | `IdentityProposalOpened` (an identity proposal for the review queue) | `media-lake.entities` |
| `events/identity-proposal-closed.schema.json` | `IdentityProposalClosed` (decided, expired, purged or subject erased) | `media-lake.entities` |
| `events/identity-proposal-apply-failed.schema.json` | `IdentityProposalApplyFailed` (a reviewer's decision could not be applied) | `media-lake.entities` |
| `events/integration-authorization-lost.schema.json` | `IntegrationAuthorizationLost` (an OAuth integration's refresh token was refused for good, or its new tokens could not be stored; the user must sign in again) | `media-lake.integrations` (token refresh worker) |
| `events/integration-reconnect-required.schema.json` | `IntegrationReconnectRequired` (an integration lost its sign-in; carries the connectors that use it so an administrator is told what to reconnect) | `media-lake.connectors` (integration authorization worker) |
| `events/identity-name-scan-requested.schema.json` | `IdentityNameScanRequested` (a one-off name-variant scan) | `media-lake.entities` |

**Entity lifecycle.** `EntityDeleted` stays the projection-removal trigger: it is committed with every Trash and published again by the purge, and the
search, embedding, graph and read-plane consumers subscribe to it. It has no schema here because
its consumers read only `tenant_id` and `entity_id`. `EntityTrashed`, `EntityRestored`,
`EntityPurging`, `EntityPurged` and `EntityMerged` carry the lifecycle meaning explicitly; every
consumer reconciles from the entity's `CORE` row rather than from the event name, so any arrival
order converges and a late event cannot rebuild a projection of a purging entity. Each consumer is
registered in `consumers.json` and fed these fixtures by a backend suite.

Shared definitions (pipeline identity, error class enum, actor, producedBy,
metadata scope/grain/alias) live in `events/common.defs.schema.json` and are
referenced with plain relative `$ref`s. The provenance / identity vocabulary
(`resourceRef`, `resourceSnapshot`, `provenance`, `generationContribution`,
`nameRevision`, `attestationPayload`) lives in
`events/provenance.defs.schema.json`; see `provenance/README.md` for its rules
and the frozen canonical-bytes golden.

## Source asset location (live-source connectors)

The TAMS connector publishes no events of its own. Contracts are separated by the
boundary they actually cross:

- `source-asset-location/source-asset-location.schema.json` is the persisted/API
  location shared by asset registration and media delivery. `provider` is
  `source` (a kind of location, never a connector type); identity is
  `source://{store}/{sourceRef}`; everything else in the locator is an opaque
  resolution hint the platform stores but never interprets. See its README.
- A connector's client for its store is the connector's own business. The TAMS
  client is a Python protocol under `shared_utilities.tams`; authentication and
  pagination are method behavior, not a JSON event.

Store-specific resolution data (a TAMS Flow id, say) locates media but never
participates in asset identity.

> Metadata-versioning events are emitted by the **scope owner**, never the
> pipeline. The middleware only drives the `PATCH /metadata` write that
> triggers them (see `openwiki/concepts/metadata-versioning.md`).

## Release flags

`release-flags/flags.json` is the one list of release flags: a feature turned on or off for
the whole deployment, deleted once the feature is released. `release-flags/flags.schema.json`
is its schema. Each flag has a kebab-case `key`, a boolean `default`, an `owner`, a `removeBy`
date (`YYYY-MM-DD`) and a one-sentence `description`. Today it holds one flag, `spaces`.

Two mirrors repeat the list, and a parity test on each side compares it with the JSON:

- Python: `RELEASE_FLAGS` in `shared_utilities.release_flags` (`layers/shared-utilities`),
  checked by `layers/shared-utilities/tests/test_release_flags.py`.
- TypeScript: `RELEASE_FLAGS` in `frontend/src/features/release-flags/catalog.ts`.

A test on each side fails once today is past a flag's `removeBy`. A platform admin's stored
value beats the catalog default (Config service, `release_flags` map of the system settings
row). The Config routes are `POST /config/ofrep/v1/evaluate/flags` (OFREP bulk evaluation),
`GET /config/release-flags` and `PATCH /config/release-flags`. A change publishes one
`ReleaseFlagChanged` event (`media-lake.config`) per flag. How to add, flip and remove a flag:
`openwiki/runbooks/runbook-release-flags.md`.

## Agent Fabric contracts

The Agent Fabric refactor adds the agents domain's shared schemas and its
events. The shared (non-event) schemas live in one directory per contract
surface, mirroring the one-directory-per-contract layout already used by
`entity-graph/`, `context-payload/` and `schema/`. Each schema has a
`<name>.valid.json` and a `<name>.invalid.json` fixture beside it (events keep
the `events/fixtures/<name>.valid.json` layout and add a `<name>.invalid.json`
sibling).

- **`agent-fabric/`** — `vocabulary.schema.json` (shared enums: EffectClass,
  RunStatus, RunKind, FabricErrorCode and siblings), `run-interrupt.schema.json`
  (RunInterrupt), `run-auth-projection.schema.json` (the sparse GSI3 run
  projection), and `service-principals.schema.json` (the service callers of the
  agents service routes, authorized by the custom authorizer).
- **`agent-runtime/`** — the runtime seam: `run-context.schema.json`,
  `run-event.schema.json`, `ingest-batch.schema.json`,
  `ingest-accepted.schema.json`, and the task seam
  `task-run-request.schema.json` / `task-run-start.schema.json`.
- **`agent-message-parts/`** — canonical history: `envelope.schema.json`
  (MessagePartEnvelope), `message.schema.json` (a role + parts), and
  `parts.schema.json` (one `$def` per part type; `a2ui.surface` reserved).
- **`agent-gateway/`** — `delegation-request.schema.json`,
  `delegation.schema.json`, and `interceptor-profile.schema.json`.
- **`teams/`** — `team-keys.schema.json`, the teams-table key shapes the
  agents service reads (owner: teams domain).
- **`auth/`** — `access-resolver-reads.schema.json`, the two resolver row
  shapes the custom authorizer and the agents service read (owner: auth domain).

The agents events live in `events/` alongside the rest, source
`media-lake.agents`, each on the `DetailBase` (required `tenant_id`,
`event_id`, `correlation_id`, `performed_by`, `schema_version`, `occurred_at`):
`agent-created`, `agent-version-published`, `agent-deleted`, `skill-created`,
`skill-version-published`, `skill-deleted`, `model-profile-changed`,
`tenant-agent-policy-updated`, `agent-task-completed`,
`agent-human-review-needed`, `agent-interrupt-opened`,
`agent-interrupt-resolved` and `agent-audit-recorded` (which carries
`run_content_read`). The Agent Fabric schemas are covered by
`tests/test_agent_fabric_schemas.py`; the events are also exercised by the
JS suite via `tests/schema-validation.test.mjs`.

## Contract rules

These are enforced by the conformance suites — breaking any of them fails CI.

1. **Draft 2020-12 only.** Every schema declares
   `"$schema": "https://json-schema.org/draft/2020-12/schema"` and an `$id`.
   `$dynamicRef`, `$dynamicAnchor`, and `$vocabulary` are forbidden.
2. **Open-content (must-ignore).** `additionalProperties: false` (and
   `unevaluatedProperties: false`) are **forbidden** anywhere in the library.
   Unknown fields must pass validation — consumers tolerate future fields.
   Every golden fixture deliberately carries an `x_`-prefixed unknown field to
   lock this in.
3. **Pipeline identity.** Events carry
   `{pipelineId, manifestDigest, pipelineVersion? | draftId?}` with **exactly
   one** of `pipelineVersion` / `draftId` set (`$defs/pipelineIdentity`). The
   `manifestDigest` (`sha256:<hex64>`) is the authoritative identity; the
   human version number is informational.
4. **Join invariant.** `created_by_run_id == node_run_id` across all event
   families: a scope-owner metadata event's `created_by_run_id`, an alias
   event's `actor.run_id`, and a representation's `produced_by.nodeRunId` all
   equal the `node_run_id` of the NodeRun that caused the write. This is what
   lets the Entity Service (sole graph projector) materialize
   `NodeRun -GENERATED-> MetaVersion` and `Representation -PRODUCED_BY-> NodeRun`.
5. **Exactly one author.** Metadata-updated events carry exactly one of
   `created_by_run_id` (workflow) / `created_by` (human).
6. **Validators are pinned.** Python consumers validate with `jsonschema`
   major 4; JS consumers with `ajv` 8 using the dedicated `Ajv2020` class —
   one draft per Ajv instance.

## Error classes (`errors/`)

`errors/error-classes.json` defines **exactly six** classes (validated by
`errors/error-classes.schema.json`). Middleware maps underlying failures onto
these at the node boundary; the `sfn_generator` derives SFN `Retry` blocks
from `retryable` + `backoff`:

| Class | Retryable | Backoff |
|---|---|---|
| `NodeThrottledError` | yes | 5s ×2.0, ≤300s, 6 attempts, honors `Retry-After` |
| `NodeTransientError` | yes | 2s ×2.0, ≤120s, 5 attempts |
| `NodeTimeoutError` | yes | 10s ×2.0, ≤120s, 3 attempts |
| `NodePermanentError` | no | 1 attempt |
| `NodeContractError` | no | 1 attempt |
| `NodeCredentialError` | no | 1 attempt |

The `errorClass` enum in `events/common.defs.schema.json` must stay identical
to the registry — a test enforces it. A `NodeRunCompleted` with
`status: "failed"` must carry a structured `error` whose `code` is one of the
six classes.

## Consumers & CI change-control

`consumers.json` registers every consuming component:

- `node-middleware-python` — `layers/node-middleware-python/python/node_middleware`
- `node-middleware-js` — `layers/node-middleware-js/nodejs/node_middleware`
- `entities-projector` — `backend/src/entities/workers/graph_sync`
- `sfn-generator` — `backend/src/pipelines/infra/sfn_generator.py`
- `tams-client-interface` — `layers/shared-utilities/python/shared_utilities/tams`

When any path in `consumers.json`'s `watch` list changes (or `consumers.json`
itself), `scripts/validate-consumers.sh` runs **every** registered consumer's
conformance command and fails if any suite fails. The `watch` list is the only
copy: the script derives its git pathspecs from it (`:(glob)` semantics, so `*`
does not cross `/`), and `--print-watch` shows exactly what it will match:

```bash
# Locally: diffs against origin/main; runs suites only when contracts changed.
# In CI: an MR pipeline diffs against the MR's diff base; main, beta and
# release/* pipelines run every suite, the same set a promotion MR runs.
contracts/scripts/validate-consumers.sh

# Force-run everything locally:
contracts/scripts/validate-consumers.sh --all

# What change detection watches:
contracts/scripts/validate-consumers.sh --print-watch
```

If you add a new consumer of these contract surfaces, you **must** register it in
`consumers.json` with a runnable `conformance.command`, and add any path it
depends on to `watch`.

## Running the suites directly

```bash
cd contracts

# Python (jsonschema 4, pytest):
uv run --with 'jsonschema[format-nongpl]>=4,<5' --with 'pytest>=8' python -m pytest tests/ -q

# JS (ajv 8 / Ajv2020, node:test):
npm install
npm test
```

## Changing a schema

1. Edit the schema and update its golden fixture together.
2. Additive, optional fields are the default evolution path (open-content
   consumers ignore what they don't know). New **required** fields, removed
   fields, or type changes are breaking — coordinate with every consumer in
   `consumers.json` first.
3. Never add `additionalProperties: false`.
4. Run `scripts/validate-consumers.sh --all` before pushing.
