---
type: Domain Reference
title: Search architecture
description: The components of the Search service, what triggers each worker, the stores it uses, and code-derived structural facts.
status: draft
owners:
- media-platform
resource_refs:
- stack:SearchServiceStack
- domain-layer:domain-search
sources:
- id: search-stack
  title: infra/stacks/search_service_stack.py
  resource: ../../../infra/stacks/search_service_stack.py
- id: search-api-handler
  title: backend/src/search/api/handler.py
  resource: ../../../backend/src/search/api/handler.py
- id: search-workers
  title: backend/src/search/workers
  resource: ../../../backend/src/search/workers
- id: seed-search-profile
  title: infra/custom_resources/seed_search_profile/handler.py
  resource: ../../../infra/custom_resources/seed_search_profile/handler.py
- id: lambda-profiles
  title: infra/constructs/compute/lambda_profiles.py
  resource: ../../../infra/constructs/compute/lambda_profiles.py
provenance:
  extracted:
  - '17 HTTP route(s) parsed from @app.<verb>() decorators (verb+path).'
  - '0 event class(es) defined in domain/events.py; 7 class(es) confirmed emitted via a direct publish_event(Class(...)) call.'
  - 'Emission mechanisms detected: direct_publish_event_class, publish_event(variable).'
  - 'CDK detail_type patterns in the service stack: EventTypes.DOCUMENT_DELETED, EventTypes.DOCUMENT_INDEXED, EventTypes.SEARCH_DEFAULT_PROFILE_CHANGED, EventTypes.SEARCH_PROFILE_ARCHIVED, EventTypes.SEARCH_PROFILE_BLOCKED, EventTypes.SEARCH_PROFILE_DEGRADED, EventTypes.SEARCH_PROFILE_DELETED, EventTypes.SEARCH_PROFILE_PUBLISHED, EventTypes.SEARCH_PROVIDER_DELETION_REQUESTED, EventTypes.SEARCH_PROVIDER_REQUESTED, EventTypes.SEARCH_PROVIDER_SYNC_REQUESTED, RepresentationRegistered, TenantDeletionRequested.'
  - 'DynamoDB table_name values declared in the service stack: DynamoConst.SEARCH_CONFIG_TABLE, DynamoConst.SEARCH_RESULT_SET_TABLE, DynamoConst.SEARCH_SAVED_MATCHES_TABLE, DynamoConst.SEARCH_SAVED_MATCH_STATE_TABLE, f"{resource_prefix}-{environment}-{DynamoConst.ASSETS_TABLE}".'
  - '8 worker directory/directories with handler.py.'
  inferred:
  - The components, triggers and stores of the Search service.
---

# Search architecture

## Components

```mermaid
flowchart LR
    client[API clients] --> gw[API Gateway]
    gw --> api[Search API function]
    api --> os[(OpenSearch projections)]
    api --> tel[(search-telemetry stream)]
    api --> cfg[(search-config table)]
    api --> rs[(search-result-set table)]
    api --> sm[(search-saved-matches table)]
    sm -->|stream| reg[Saved match registrar]
    reg --> perc[(saved-matches percolator index)]
    api --> models[Models service]
    api --> idx[Indexes service]
    api --> router[Intent router alias]
    api --> kb[Bedrock knowledge base]
    api --> bus{{Event bus}}
    bus --> q1[search-profiles queue]
    bus --> q2[block-mapping-fanout queue]
    bus --> q3[search-providers queue]
    bus --> seedfn[Tenant seed function]
    q1 --> proj[Profile projector]
    q2 --> fan[Block mapping fan-out]
    q3 --> prov[Provider provisioner]
    q3 -. delayed polls .-> q3
    proj --> cfg
    seedfn --> cfg
    fan --> os
    fan --> cfg
    fan --> bus
    prov --> kb
    prov --> cfg
    prov --> s3[(KB mirror and supplemental buckets)]
    prov --> bus
```

The diagram shows the API function with the services and stores it reads, the three queues that
feed the workers, and the tenant seed function. The provisioner re-queues delayed messages to its
own queue to poll Bedrock.

`SearchServiceStack` deploys these resources. The stack looks up the shared API Gateway, authorizer,
VPC, security group, OpenSearch endpoint and OpenSearch category roles from SSM parameters, so it
owns no network or cluster resource.

### API function

The function serves every route under `/search` from `backend/src/search/api/`. It runs in the VPC
with the `search` OpenSearch category role as its execution role, the memory ceiling of 10,240 MB
and a 35-second timeout. It carries the Search domain layer and the OpenSearch client layer. The
function also serves the health route (`GET` `/search/health`), which runs an index-level check
against the default tenant's asset read alias. Powertools does not capture responses in traces.

Profile authoring is not served here. The Config service owns `/config/settings/search/*`.

The function holds these grants beyond its table access: `events:PutEvents` on the bus for the
provider events; `bedrock:Retrieve`, `GetKnowledgeBase`, `GetDataSource`, `GetIngestionJob` and
`ListIngestionJobs` on the account's knowledge bases; `execute-api:Invoke` on the rerank route only;
`dynamodb:GetItem` and `Query` on the models runtime table and `kms:Decrypt` through DynamoDB for that
table; and `lambda:InvokeFunction` on the router's `live` alias only.

### Workers

| Worker | Trigger | Purpose |
|---|---|---|
| `project_search_profiles` | Config's six search profile lifecycle events, through the `search-profiles` queue (batch size 10) | Project profiles into the `search-config` table. Runs outside the VPC. |
| `derive_bindings` | `ContentIndexReconciled` from Indexes, through the `derive-bindings` queue (batch size 10, visibility timeout 360 s) | Read the field mappings of the flagged paths, derive the bindings and write a new revision when one changed. Runs in the VPC under the read-only `search` OpenSearch role. |
| `register_saved_match` | The `search-saved-matches` table stream, saved-match rows only (batch size 25, 3 retries, a dead-letter queue) | Write or remove the saved match's document in the tenant's percolator index. Own OpenSearch role. See [saved matches](saved-matches.md). |
| `reregister_saved_matches` | `ContentIndexReconciled` from Indexes, through the `reregister-saved-matches` queue (batch size 10, visibility timeout 360 s) | Rebuild the tenant's saved matches against the current mapping. Own OpenSearch role. |
| `saved_match` | `DocumentIndexed` and `DocumentDeleted` from Assets and Entities, through the `evaluate-saved-matches` queue (batch size 10, at most 10 concurrent invocations, a dead-letter queue, a backlog alarm) | Read the changed document, percolate it against the tenant's saved matches and publish `SavedMatchHit` and `SavedMatchMiss` for what changed. Own OpenSearch role (read only). See [saved matches](saved-matches.md#the-match-worker). |
| `backfill_saved_match` | The `backfill-saved-match` queue (batch size 1, visibility timeout 360 s, 5 deliveries then the dead-letter queue); each message runs a bounded slice of one job and sends the next | Scan the tenant's content read alias with the saved match's compiled rule and publish `SavedMatchHit` events, then `SavedMatchBackfillCompleted`. Own read-only OpenSearch role on the content read aliases. See [saved matches](saved-matches.md#backfill). |
| `tenant_erasure` | `TenantDeletionRequested` from Tenants, through the `erase-saved-matches` queue (batch size 1, at most 2 concurrent invocations, 20 deliveries then the dead-letter queue, a depth alarm) | Delete the tenant's saved-match and match-state rows and its percolator index, then publish `TenantDataErased` with `domain` `search-saved-matches`. Own OpenSearch role with `indices:admin/delete` on `saved-matches_*` only. See [saved matches](saved-matches.md#tenant-erasure). |
| `provision_search_provider` | The provider request, deletion and sync events of Search, `RepresentationRegistered` from Assets and `TenantDeletionRequested` from Tenants, through the `search-providers` queue (batch size 1, visibility timeout 6 min), and its own delayed messages | Provision, sync and delete the tenant's knowledge base. Allows a recursive loop, because it re-queues itself. |
| `search-profile-seed` | A CloudFormation custom resource | Seed the default profile and bindings for the `default` tenant. Memory profile `API_LIGHT`, 2-minute timeout, arm64. |
| `search-profile-tenant-seed` | `TenantCreated`, delivered directly to the function with up to 8 retries | Seed the default profile for a new tenant. |

Each queue has a dead-letter queue, a depth alarm and failed-message escalation. A message is
dead-lettered after three deliveries. A CloudWatch alarm fires when the profile projector or the
provider provisioner reports an error within five minutes.

## Stores

| Store | Written by | Read by |
|---|---|---|
| `search-config` table (on demand, no secondary indexes, point-in-time recovery on) | The profile projector, the bindings worker, the provisioner, the API function (providers) and the seed functions | The API function and the workers |
| `search-result-set` table (on demand, time to live on `expires_at`, point-in-time recovery off) | The API function | The API function |
| The tenant's content indexes (`assets_{tenant}`, `entities_{tenant}`) | The indexers of Assets and Entities; created and mapped by Indexes | The API function, the graph search and the bindings worker |
| `search-saved-matches` table (stream with both images, point-in-time recovery on) | The API function (`PUT /search/saved-matches/<owner_ref>`, `DELETE /search/saved-matches/<owner_ref>`, `POST /search/saved-matches/<owner_ref>/backfill`) and the backfill worker (its job rows) | The registrar (through the stream), the re-registrar, the match worker and the backfill worker. See [saved matches](saved-matches.md). |
| `search-saved-match-state` table (on demand, no stream) | The match worker and the backfill worker (a hit it emits) | The match worker |
| `saved-matches_{tenant}` percolator indexes | The registrar and the re-registrar | The match worker |
| `search-telemetry` index | The API function | Analysis outside the service |
| KB mirror and supplemental S3 buckets | The provisioner and Bedrock | Bedrock |

See [overview](overview.md#data-model) for keys and retention. The stack owns the three tables.

## Related

- [Overview](overview.md)
- [Events](events.md)
- [API](api.md)
- [Projections](projections.md)
- [Providers](providers.md)
- [Saved matches](saved-matches.md)

---

Every section from here to the end of the page is derived from the code by
`tools/knowledge/refresh_structural_facts.py` and is not edited by hand.

## Structural facts

<!-- generated:facts:begin -->
## HTTP API (17 routes, verified from decorators)

- **GET** (5): `/search/capabilities`, `/search/profiles`, `/search/providers`, `/search/providers/<provider_id>`, `/search/rule-fields`
- **POST** (9): `/search`, `/search/collections/<collection_id>`, `/search/graph`, `/search/providers`, `/search/providers/<provider_id>/sync`, `/search/saved-matches/<owner_ref>/backfill`, `/search/saved-matches/preview`, `/search/suggestions`, `/search/telemetry`
- **PUT** (1): `/search/saved-matches/<owner_ref>`
- **DELETE** (2): `/search/providers/<provider_id>`, `/search/saved-matches/<owner_ref>`

## Events

No `domain/events.py` class definitions in this package.

Confirmed emitted via direct `publish_event(Class(...))` (7): `ProjectionRevisionActivated`, `SearchProviderDeleted`, `SearchProviderDeletionRequested`, `SearchProviderFailed`, `SearchProviderReady`, `SearchProviderRequested`, `SearchProviderSyncRequested`.

Also emitted via factory/helper call(s): `list()`.

> Emission also uses indirection (publish_event(variable)), so the confirmed-direct list is a **lower bound**; the full emitted set was not exhaustively traced.

## Consumed events (registry)

`contracts/consumers.json` registers this domain as consuming: `content-index-reconciled`, `document-deleted`, `document-indexed`, `tenant-deletion-requested`. Corroborate with the domain CDK rule before treating as live.

## CDK EventBridge detail-type patterns

`EventTypes.DOCUMENT_DELETED`, `EventTypes.DOCUMENT_INDEXED`, `EventTypes.SEARCH_DEFAULT_PROFILE_CHANGED`, `EventTypes.SEARCH_PROFILE_ARCHIVED`, `EventTypes.SEARCH_PROFILE_BLOCKED`, `EventTypes.SEARCH_PROFILE_DEGRADED`, `EventTypes.SEARCH_PROFILE_DELETED`, `EventTypes.SEARCH_PROFILE_PUBLISHED`, `EventTypes.SEARCH_PROVIDER_DELETION_REQUESTED`, `EventTypes.SEARCH_PROVIDER_REQUESTED`, `EventTypes.SEARCH_PROVIDER_SYNC_REQUESTED`, `RepresentationRegistered`, `TenantDeletionRequested`

Literal/symbolic patterns from the service stack; symbolic constants are not rewritten as guessed wire values.

## Worker directories with handler.py (8)

`backfill_saved_match`, `derive_bindings`, `project_search_profiles`, `provision_search_provider`, `register_saved_match`, `reregister_saved_matches`, `saved_match`, `tenant_erasure`

Trigger type (queue/stream/schedule/rule) is not inferred from the name; check the CDK event source.

## Python domain modules (34)

`channel_execution`, `channel_weighting`, `composite_cursor`, `diversity`, `eval_run`, `eval_stats`, `evaluation`, `exceptions`, `field_binding`, `field_order`, `fusion`, `fusion_eval`, `grammar`, `graph_executor`, `graph_plan`, `modality_mapping`, `moment_merge`, `phase_timings`, `plan`, `profile`, `provider_events`, `query_builder`, `request_shaping`, `rerank`, `rerank_rendering`, `result_set`, `rule_document`, `rule_query`, `saved_match`, `saved_match_backfill`, `saved_match_events`, `search_provider`, `telemetry`, `tenant_erasure`

## DynamoDB tables (declared in service stack)

`DynamoConst.SEARCH_CONFIG_TABLE`, `DynamoConst.SEARCH_RESULT_SET_TABLE`, `DynamoConst.SEARCH_SAVED_MATCHES_TABLE`, `DynamoConst.SEARCH_SAVED_MATCH_STATE_TABLE`, `f"{resource_prefix}-{environment}-{DynamoConst.ASSETS_TABLE}"`

## shared_utilities imports (AST)

`(root)`, `content_indexes`, `events`, `exceptions`, `health_route`, `models`, `runtime_registry`, `service_signing`, `service_urls`, `sqs_send`
<!-- generated:facts:end -->
