---
type: Domain Reference
title: Search events
description: The events the Search service publishes and consumes, how they are delivered and which handler reacts to each.
status: draft
owners:
- media-platform
sources:
- id: search-provider-events
  title: backend/src/search/domain/provider_events.py
  resource: ../../../backend/src/search/domain/provider_events.py
- id: search-derive-bindings-handler
  title: backend/src/search/workers/derive_bindings/handler.py
  resource: ../../../backend/src/search/workers/derive_bindings/handler.py
- id: search-profile-projector
  title: backend/src/search/workers/project_search_profiles/handler.py
  resource: ../../../backend/src/search/workers/project_search_profiles/handler.py
- id: search-provisioner
  title: backend/src/search/workers/provision_search_provider/handler.py
  resource: ../../../backend/src/search/workers/provision_search_provider/handler.py
- id: search-providers-route
  title: backend/src/search/api/routes/providers.py
  resource: ../../../backend/src/search/api/routes/providers.py
- id: search-constants
  title: infra/constants/_services/search.py
  resource: ../../../infra/constants/_services/search.py
- id: search-stack
  title: infra/stacks/search_service_stack.py
  resource: ../../../infra/stacks/search_service_stack.py
- id: seed-search-profile
  title: infra/custom_resources/seed_search_profile/handler.py
  resource: ../../../infra/custom_resources/seed_search_profile/handler.py
- id: consumers
  title: contracts/consumers.json
  resource: ../../../contracts/consumers.json
---

# Search events

## Overview

Search publishes its events with the source `media-lake.search`. Where an event has a schema, the
schema in `contracts/events/` is the contract and its page under `openwiki/contracts/` documents
it. The provider events have no schema and are described by their classes in
`backend/src/search/domain/provider_events.py`. Search publishes no event for a search request.

## Delivery

- EventBridge delivers at least once. Every consumer is idempotent: the profile projector writes a
  revision only if it is not older than the stored one, the bindings worker derives the same bindings from
  the same mapping and writes a revision only when a binding differs, and the provisioner ignores an event for a provider that is not in
  the state the event expects.
- Each worker reads from an SQS queue that has a dead-letter queue. A message is dead-lettered after
  three deliveries. The three workers report partial batch failures, so one failing message does
  not return its whole batch.
- Search publishes an event after it has written its own state. There is no outbox. The bindings
  worker logs a failed publish of `ProjectionRevisionActivated` and continues, because the
  bindings are already written.
- The provisioner also sends its own follow-up messages straight to its queue (a delayed poll of an
  ingestion job and a delayed automatic sync). These messages carry the source `media-lake.search`
  and the detail type `SearchProviderSyncRequested` or `SearchProviderAutoSyncDue`, but they do not
  go through the event bus.

## Emitted events

| Event | Published when | Publisher | Contract |
|---|---|---|---|
| `ProjectionRevisionActivated` | A new binding projection revision was written. It carries every binding of the revision. | `derive_bindings` | `projection-revision-activated` |
| `SearchProviderRequested` | A provider was added. | API function | — |
| `SearchProviderDeletionRequested` | A provider was marked for deletion. | API function | — |
| `SearchProviderSyncRequested` | A sync was requested through the API, or by the stale-status check of the list and read routes. | API function | — |
| `SearchProviderReady` | The first ingestion job of a provider completed, or a later job completed. Carries the knowledge base id and the count of documents indexed. | `provision_search_provider` | — |
| `SearchProviderFailed` | A provisioning or ingestion step failed. Carries the stage and the error, cut to 500 characters. | `provision_search_provider` | — |
| `SearchProviderDeleted` | A provider and its resources were removed. Carries the knowledge base id. | `provision_search_provider` | — |

The provider events carry `tenant_id` and `provider_id`. The three request events also carry
`performed_by`, and the sync request carries `poll_job_id`.

## Consumed events

| Event | Source | Handled by | Effect |
|---|---|---|---|
| `SearchProfilePublished`, `SearchProfileDegraded`, `SearchProfileBlocked`, `SearchProfileArchived` | Config | `project_search_profiles` | Upserts the profile into the read model. See [profiles](profiles.md). |
| `SearchDefaultProfileChanged` | Config | `project_search_profiles` | Moves the tenant default pointer. |
| `SearchProfileDeleted` | Config | `project_search_profiles` | Deletes the profile row. |
| `ContentIndexReconciled` | Indexes | `derive_bindings` | Derives the field bindings of an active `assets` or `entities` run. See [projections](projections.md). Contract `content-index-reconciled`. |
| `SearchProviderRequested`, `SearchProviderDeletionRequested`, `SearchProviderSyncRequested` | Search | `provision_search_provider` | Provisions, deletes or syncs the provider. See [providers](providers.md). |
| `RepresentationRegistered` | Assets | `provision_search_provider` | Arms an automatic sync when a viewing proxy appears. Contract `representation-registered`. |
| `TenantDeletionRequested` | Tenants | `provision_search_provider` | Deletes the tenant's provider. Contract `tenant-deletion-requested`. |
| `TenantCreated` | Tenants | `search-profile-tenant-seed` function | Seeds the default profile for the tenant. Contract `tenant-created`. |

`contracts/consumers.json` registers the `derive_bindings` worker as a consumer of
`content-index-reconciled` and a producer of `projection-revision-activated`.

## Related

- [Overview](overview.md)
- [Architecture](architecture.md)
- [Profiles](profiles.md)
- [Projections](projections.md)
- [Providers](providers.md)
