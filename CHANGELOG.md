# Changelog

All notable changes to Media Lake 2.0. Generated from the titles of merged changes; do not edit by hand.

## [2.0.0-beta.3] — 2026-12-15

### Fixes

- **release:** Reword the beta.2 notes so publish:github can push

## [2.0.0-beta.2] — 2026-12-15

### ⚠ Breaking changes

- **connectors:** ConnectorProvisioner.provision_connector no longer takes inventory_destination_bucket and no longer returns inventoryConfigId; the s3_inventory_config runtime resource type is gone — nothing to do, no caller used the report.
- **infra:** The seven old buckets and the INFRASTRUCTURE_BUCKET env var of the sync engine and processor are gone — fresh deploys create `reports`; nothing is migrated.
- **backend:** Satellite artifact buckets are {prefix}-{env}-artifacts-{account}-{region} and location code keys start with layers/ — redeploy and re-provision satellites instead of reusing connector-artifacts buckets
- **infra:** Layer-artifacts, connector-artifacts, node-lambda-artifacts and nodes-content buckets and their SSM bucket parameters are gone — deploy fresh and read the artifacts bucket from /{prefix}/{env}/artifacts/bucket-name
- **uploads:** Asset uploads land under user/ not assets/, the core registration handoff, managed:media-assets and MEDIA_ASSETS_BUCKET are gone — use the uploads bucket and its connector
- **infra:** The media-assets bucket and /mediaconvert/output-bucket-name are gone — use the uploads bucket
- Node layers no longer know managed:media-assets or MEDIA_ASSETS_BUCKET — nodes write to the pipeline data bucket
- **infra:** Bucket, SSM paths and PIPELINE_DATA_BUCKET are renamed — redeploy; use RUNTIME_DATA_BUCKET.
- **agents:** Run store keys move from runs/ to agent-runs/ and the agent-runs bucket and its SSM paths are gone — redeploy; nothing is migrated.
- **models:** Models-async-output bucket removed and keys moved — redeploy; MODELS_ASYNC_OUTPUT_BUCKET now names the runtime-data bucket.
- **webhooks:** Webhook-bodies bucket removed — redeploy; S3BodyStore needs WEBHOOKS_BODY_KMS_KEY_ARN to put.
- **infra:** MediaConvert and router grants narrowed — redeploy; they write only under executions/.
- **connectors:** A connector can no longer be created on a platform bucket other than the managed intake bucket; roles created before this change keep their policy until the next refresh — re-run the provisioning refresh.
- **infra:** These roles can no longer read other platform buckets (infrastructure, reports, artifacts, display) through a wildcard — name the bucket and prefix in a separate statement
- **uploads:** A single-part PUT must send the returned x-amz-tagging header — use the headers from the presign response
- **pipelines:** Pipeline roles lose access to other platform buckets and write access to uploads and package prefixes — redeploy; a deploy worker without PLATFORM_BUCKET_ARN_TEMPLATE cannot create pipeline roles.
- **infra:** MediaConvert can no longer read other platform buckets — sources must come from those prefixes or a connector bucket.
- **models:** Models roles lose read on other platform buckets — model inputs must sit under those prefixes.
- **models:** Model runtime roles lose access to other buckets in the account — redeploy.
- **infra:** S3 buckets and their env vars are renamed and merged with no data migration, so deploy to a fresh environment; POST /users and PATCH /users/{id} accept camelCase keys only (givenName, familyName, tenantId).
- **entities:** The `portrays` relationship type is withdrawn and `person.identityKind` no longer accepts `fictional_character` or `animated_character`. Create character entities and link the people or assets that play them with `depicts`.

### Features

- **connectors:** Box connector, S3 and TAMS 1.1.0, async create and connector hardening
- **models:** Self-host image, video and upscaling models on SageMaker instance pools
- **models:** Add SeedVR2 7B, keep audio in upscales, add an upscale UI, fail no-GPU creates sooner
- **collections:** Redesign collections with hierarchy, saved-match rules and an access projection
- **entities:** Put provenance in one readable panel and fix entity page layout
- **entities:** Map story places and characters to the places and people that played them
- **network:** Add optional VPC endpoints and network documentation
- **entities:** Give organizations and topics a designed page
- **entities:** Use one page layout for every entity type

### Fixes

- **cicd:** Stop the pipeline source download failing on a SIGPIPE race
- V1 fix parity (6 fixes) and ffprobe major pin
- **search:** Return images and audio from semantic search and use a minimum similarity slider
- **connectors:** Honor prefixFilter in sync, count skipped objects
- **prompts:** Keep the whole value typed into an empty prompt slot
- **canvas:** Save the setting the assistant clears instead of the old value
- **agents:** Point the assistant at chat models for image analysis
- **auth:** Let the assistant search pipeline templates
- **nodes:** Take a planned window's rate and span from the plan in extract-frames
- **layers:** Stop the connector layer build failing on a SIGPIPE from tar
- **v2:** Batch fixes from code triage and live validation
- **visual:** Confirm the manual sync in the corpus ingest test
- **visual:** Open the node panel from the step's name, not the node's centre
- **indexes:** Say why a content index was refused for capacity
- **extensions:** Use generic example names in load-output tests and presets
- **erasure:** Erase a deleted tenant's assets, connectors and notifications, and fix the Agents ack
- **indexes:** Allow four times the shards per heap in the capacity guard
- **entities:** Play live-source assets in the feature header player
- **models:** Let seedvr-serving start with the platform's staged bundle manifest
- **visual:** Open the node panel from its settings button
- **infra:** Place a two-zone OpenSearch domain in exactly two subnets
- **pipelines:** Route video MediaConvert cannot read through a ProRes mezzanine
- **deprovision:** Sweep legacy inventory rows and count a deleted bucket as absent
- **infra:** Let an environment deployed before the Collections redesign update in place
- **pipelines:** Make a run readable in the list, the run panel, the canvas and the run chain
- **visual:** Expect the asynchronous connector create
- **visual:** Share a collection with a team through its grant route
- **visual:** Fit the canvas before opening a node panel
- **feedback:** Name the confirm dialog by its title
- **pipelines:** Stop one pipeline name showing several times in the Execution History filter
- **models:** Make the upscale UI usable: asset menu, picker, source file and saving
- **deploy:** Sign the post-deploy check with a caller proof and hide it in logs
- **ci:** Run contract consumers on main and resync the TAMS contract copies

### Refactoring

- **pipelines:** Rework the pipeline run views, with fixes from a dev4 pass
- **infra:** Consolidate S3 buckets 27 to 14 and keep wildcard grants off platform buckets
- **pipelines:** Decide run ownership by lookup and group runs by pipeline lineage

### Documentation

- **adr:** Cross-domain data-access refactor decisions

### Other changes

- Bring in the shared remote copy engine
- Bring in the Box API client
- Bring in OAuth sign-in with Box as the first provider
- Bring in per-type connector webhook profiles with Box
- Bring in source facts and the source copy tags contract
- Bring in sign-in hardening and the connector reconnect state
- Bring in TAMS 1.1.0, declared published events and profile-neutral webhook code
- Bring in the S3 1.1.0 worker split
- Bring in the Box connector package 1.0.0
- Bring in the Box delete cleanup, unwatch and late retry reports
- Bring in the admin notice when an integration's sign-in is lost
- Bring in the Box connector's web app pieces
- Bring in feat/box-root-sync
- Bring in feat/box-detail-page
- Bring in the live setup progress for connector creation
- Bring in asynchronous connector creation with step-by-step progress
- Bring in webhook mode for the Box connector
- Bring in the faster Box asset updates (report function, give-up record, retry action)
- Bring in resource recording as plan steps run and the end-to-end build tests
- Bring in Box worker hardening (stale queued sweep, one call total, root webhooks, folder stamps)
- Bring in dead-letter queue depth in health and the forced delete
- Bring in the review's screens and the asset update retry route
- Bring origin/main into the Box connector branch
- T2.5 permission groups
- T0.2 event contracts
- T1.1 entity doc_seq
- T1.4 rule document and catalog
- T1.11 batch hydration
- T3.1 stack skeleton
- T1.2 T1.3 document and entity events
- T2.2 access module
- T3.3 collections indexer
- T3.2 models and repositories
- T1.5 percolator and saved matches
- T2.1 authz projection
- T1.9 T1.10 collection_ids
- T3.8 items and counts
- T3.16 relay
- T1.6 T1.8 match worker
- T3.4 collections CRUD and hierarchy
- T2.3 T2.4 T2.6 projection reader and switches
- T3.7 grants and ownership
- T1.7 saved-match backfill into the integration branch
- T1.7 backfill (resolved)
- T3.5 path rewrite and indexer fix
- T4 callers
- T3.17 auth follow-ups
- T3.9 rules
- F1 F2 frontend data layer
- T3.6 delete, recover and purge
- T3.12 cover and T3.14 favorites
- T3.10 lifecycle consumers, orphans, erasure
- T3.11 types, schema validation
- Integration of T3.6 T3.10 T3.11 T3.12 T3.14
- T3.13 actions
- F9 F10 F11 actions admin rewire
- F5 F6 rules panel and sharing
- F7 F8 cover and types admin
- F3 F4 tree and detail
- T3.15 T3.18 T3.19 gaps
- D2 deploy validation
- D1b other docs guide records
- D1a collections domain docs
- T3.20 on-behalf-of teams
- Notifications for grants
- Collections defect fixes
- Frontend wiring and gaps
- Verify docs
- Verify frontend
- Verify infra
- Verify backend
- Final fixes
- Deploy-validation fixes from the dev20 run
- Deploy-validation fixes D and E from the dev20 rerun
- Deploy-validation fix F (saved-match evaluator may publish events)
- Purge and erasure fixes G, H, I and checks 11/19 automation
- Defect J, Search erases a deleted tenant's saved-match data
- Saved-match size watch fix N and suite fixes from the erasure re-run
- Origin/main into the Collections redesign
- Post-deployment QA fixes (D1 to D12, item existence check, stream batching)
- QA pass 2 fixes (N1, N2, N4 to N7, D8)
- Retest fixes F1 and F2
- D2-fallback
- N3-field-removed
- Erasure-rows
- Erasure-bucket-audit
- F2-asset-seq
- F3-audit-late
- F1-f4-logs
- Audit-search-erasure
- Erasure-perms
- Ancestor-fallback
- Erasure-noise
- Erasure-redrive
- Main into refactor/collections
- Audit-noise
- Infra-roles
- Indexer-race
- Sync-erasure
- Erasure-window
- Origin/main into collections refactor
- Erasure-leftovers
- Main into refactor/collections
- Root-orphans

### Maintenance

- **merge:** Bring origin/main into the bucket consolidation branch
- **merge:** Bring origin/main into the bucket consolidation branch
- Merge origin/main into fix/pipeline-failures
- **merge:** Merge main into fix/entities-ui-quick-fixes
- **merge:** Merge main into docs/cross-domain-access-adr
- Remove internal planning labels and add the Guidance solution id
- **remote-copy:** Serialize every moto table call in the shared fixture

## [2.0.0-beta.1] — 2026-12-07

First build on this line, so there is no earlier release to compare against or upgrade from, and no breaking changes are listed. Merge requests included, by type:

- Features: 210
- Fixes: 368
- Performance: 7
- Refactoring: 39
- Documentation: 43
- Other changes: 68
- Maintenance: 127

Every release after this one lists its changes in full in `CHANGELOG.md`.
