# Changelog

All notable changes to Media Lake 2.0. Generated from the titles of merged changes; do not edit by hand.

## [2.0.0-beta.4] — 2026-12-23

### ⚠ Breaking changes

- **auth:** Refuse every service call without a verified identity
- **infra:** Remove the service identity migration stack
- **schema:** The block and field PATCH routes need If-Match; send the ETag of the last GET.
- **collections:** Collection types bind {namespace}; POST /collections/{id}/upgrade-type is removed.
- **frontend:** Remove the schema profile and mount screens
- **schema:** The create-version and publish-major routes are replaced by the draft routes and version rows are rekeyed; redeploy from scratch.
- **tenants:** PATCH /tenants/{id}/features and PATCH /config/system refuse semanticSearch, workflowCanvas and onboardingEnabled with a 400, and responses no longer carry them — stop sending and reading those three members.
- **private:** Network.private_api and network.private_ui are no longer accepted in deploy-config.yaml. Use network.private_deployment. The feature has not been released, so only environments deployed from main are affected.
- **entities:** A relationship table no longer draws a "Linked" column unless its definition lists a column with source `linked`.
- **entities:** The `has-participant` relationship type (2.0.0) drops the `participantRole` field for the free-text `role` field — read `role` instead, and analyse a source again to fill it on existing links.
- **tenants:** Tenant API and system settings API names change, and every tenant setting returns to its default on upgrade; an operator must set them again.
- **tenants:** Tenant API field featureFlags/apiKeys is now settings/apiKeysEnabled, with no fallback read of the old names.
- **tenants:** Tenant `featureFlags` is now `settings`, its member `apiKeys` is `apiKeysEnabled`, `PATCH /tenants/{id}/features` is `PATCH /tenants/{id}/settings`, and `/config/system` `featureFlags` is `tenantDefaults`; every stored tenant setting returns to its default on upgrade — set tenant…
- **schema:** Metadata writes need a schema block and are checked against it, profiles and mounts are removed, block versions are MAJOR.MINOR.PATCH, technical search fields and several namespaces and keys are renamed, and service calls need a verified identity — destroy the environment and dep…
- **infra:** Cdk -c custom_domain_name/hosted_zone_id/hosted_zone_name/certificate_arn/web_acl_arn fail the synth — set cloudfront.custom_domain and cloudfront.waf.web_acl_arn per environment in deploy-config.yaml
- **entities:** A relationship write whose metadata carries a key the relationship type does not declare, and that is not a platform key, is refused with `422 ENT_EDGE_METADATA_INVALID`. Declare the field on the relationship type or drop the key.
- **prompts:** The prompt content format, prompt API, node prompt parameters and shipped prompt, node and pipeline template versions are replaced — deploy v3 as a new deployment; there is no migration.
- **infra:** Remove the connector settings migration stack
- **schema:** The block settings `titleField`, `subtitleField`, `thumbnailField`, `geoField`, `colorBy` and `confidenceField` are removed with no migration — set a `job` on the field's `presentation.fieldDisplay` entry instead, and deploy environments fresh.
- **connectors:** Box 2.0.0 on the landing shape, without a copy target
- **connectors:** Remove the copy target mechanism
- **connectors:** Box connector 1.0.0 and its `copy_target` setting are removed — delete each Box connector and create it again on version 2.0.0
- **audit:** The audit-logs and activity-logs indexes and the purge worker are removed — events are written to activity-events-* and expire by TTL; old data is not migrated.
- **audit:** The /audit routes are removed — use /activity, /activity/facets, /activity/{id} and /activity/export.
- **permissions:** Platform.audit:* and view_audit are removed — grant platform.activity:* and activity:read, activity:list or activity:export.
- **activity:** /platform/audit and the old audit viewer are removed — use /platform/activity and /settings/activity.
- **audit:** The /audit routes, platform.audit:* and view_audit are removed and old audit indexes are not migrated — use /activity, platform.activity:* and activity:read, activity:list or activity:export.
- **pipelines:** `GET /pipelines/{id}` no longer returns `runAsState` and `PATCH /pipelines/{id}` no longer returns `runAsSync`. A run-as that exists only as role tags on an older deployment is not read.
- **pipelines:** `/collections/all` is removed, and `GET /pipelines/{id}` / `PATCH /pipelines/{id}` no longer return `runAsState` / `runAsSync` — open `/collections`; a run-as takes effect when saved, so there is nothing to wait for.
- **schema:** Declare interview participants, transcript coverage and every enum value name
- **schema:** The interview schemas declare `participants`, and object list items draw only by a catalog `itemLabel` — re-import the interview schema and redeploy.
- **assets:** Share link retry keys and pipeline links; holds released by people only
- **nodes:** Delete image-metadata-extract and agent-workflow
- **nodes:** Run audio-normalize-fargate from audio-normalize's source
- **pipelines:** The run lineage reaches every node, and the root run is derived on the server
- **pipelines:** The image-metadata-extract and agent-workflow nodes are removed and pipeline service callers can no longer release holds or create share links without an expiry — use image-metadata, release holds as a person, and send expiresInHours.
- **schema:** Remove mood and take programme story type from the segment kind
- **schema:** The mood field is removed and programme segment story types are now segment kinds — re-import the news persona package.

### Features

- **review:** Add an identity review screen and declutter the left menu
- **templates:** Bring the models a resource needs into its import plan
- **network:** Let runtime models share the private subnets
- **infra:** Apply a deploy config kept in S3, overriding every setting
- **infra:** Deploy with a private API and a private web UI
- **templates:** Hold a pipeline off until the models it needs are ready
- **agents:** Play live-source assets inline in Claude
- **auth:** Style the hosted sign-in pages as Media Lake
- **private:** Run the AI assistant in a private deployment
- **assets:** Give a live-source card a picture
- **schema:** Let a block choose which fields a card shows
- **config:** Add release flags read through OpenFeature
- **entities:** Design entity pages from widgets, columns and empty rules
- **private:** One private_deployment setting, no WebSocket API, and polling instead
- **api-keys:** Hold Create and Rotate until the tenant setting is known
- **deploy:** Sweep leftover resources in pre-deploy validation and deprovision custom resources
- **connectors:** Add a store clock setting to TAMS connectors
- **prompts:** Rebuild prompt authoring with a playground and generation prompts
- Show index readiness per field and close the schema follow-up gaps
- **schema:** Give fields jobs, units and translated names instead of name rules
- **release-flags:** Let every service function read release flags
- **connectors:** Google Cloud Storage and Azure Blob connectors on a landing bucket
- **pipelines:** Add the service nodes for search, read, state, comment and notify
- **audit:** Rebuild the audit log as one Activity service
- **pipelines:** Add collections nodes, a pipeline run-as and edit decision list nodes
- **schema:** Declare interview participants, enum value names and stale lane writes
- **activity:** Name people and label every event in the Activity log
- **pipelines:** Add hold, share link, entity, team, sync, vision and generation nodes
- **schema:** Name the known values of open enums
- **spaces:** Merge shell split into spaces branch
- **spaces:** Merge page moves into spaces branch
- **spaces:** Merge agent version 1.1.0 into spaces branch
- **spaces:** Merge the Agents tracer ticket into spaces branch
- **spaces:** Merge the preferences ticket into spaces branch
- **spaces:** Merge the strings ticket into spaces branch
- **spaces:** Merge the Spaces branch into the Space header change
- **spaces:** Merge the Space header ticket into spaces branch
- **spaces:** Merge the shell and launcher ticket into spaces branch
- **spaces:** Merge the SDK ticket into spaces branch
- **spaces:** Merge the Agents tabs ticket into spaces branch
- **spaces:** Merge the assign screen ticket into spaces branch
- **spaces:** Merge the library ticket into spaces branch
- **spaces:** Merge the sync validation ticket into spaces branch
- **spaces:** Merge the social feed ticket into spaces branch
- **spaces:** Merge the Agents live fixes into spaces branch
- **spaces:** Merge the launcher look (MR 941)
- **spaces:** Centre the launcher, see-through bar, logo, tenant switcher
- **spaces:** See-through bar on every page and Console's brand moved into it
- **spaces:** Agents shows search results as Console's asset cards
- **spaces:** Save where the user left each Space and list it with chats as recent sessions
- **spaces:** Agents interface redo: three panels, new chat view, session list, results panel
- **agents:** Folders for conversations (menu and mouse drag)
- **spaces:** A launcher tile press starts a new conversation
- **spaces:** Put Spaces behind the spaces release flag, default off
- **spaces:** Draw the shell top bar after the launcher mock-up
- **spaces:** Add Spaces: launcher, Agents, Library, SDK and the Assign screen

### Fixes

- **auth:** Longer Cognito passwords, configurable via cognito.password_min_length
- **collections:** Let the collections API describe its table for the health check
- **templates:** Drop the old model failure when Retry waits again
- **templates:** Stop the import pages contradicting themselves
- **templates:** Let the publish paths publish a new release
- **templates:** Make a cancelled import stop instead of finishing
- **layers:** Search only the extraction directory for ffprobe, and stop a test leaking sys.path
- **layers:** Keep the connector build's downloads in a private directory
- **release-flags:** Name a tenant in the signed flag read
- Fix Resume, silent files, crowded lanes and the teardown tool
- **release-flags:** Count failed reads, undo unrecorded flips, stop idle polling
- **entities:** Clear the open entity page findings: counts, faces access, portraits, table columns
- **visual:** Test the phone header's More button on a cut summary
- **connectors:** Classify .off, .dae and .3mf as 3D models in worker 1.1.0
- Make config dumps load back and fix local test tooling
- **frontend:** Open real pages from /workflows and /settings/branding
- **deploy:** Stop the deploy-start residue check refusing every fresh deploy
- **entities:** Refuse undeclared link fields, warn on unchecked columns, and keep counts in step
- **deploy:** Say that a forced delete also leaves DELETE_SKIPPED resources
- **visual:** Mask the team date and wait for members in detail shots
- Seed type field summaries and read lane rows from one upstream
- **cleanup:** Page Athena workgroups and add KeepBuckets
- **cleanup:** Delete the EventBridge V2 bus through Cloud Control, not the eventbridgev2 client
- **indexes:** Backfill pending loose paths instead of leaving them pending
- **infra:** Check only the image parameters the node image build writes
- **infra:** Compare deployed templates with non-ASCII characters as CloudFormation stores them
- **i18n:** Call release flags "indicateurs de fonctionnalité" in French
- **schema:** Remove mood and take programme story type from the segment kind
- **spaces:** Merge the live-look fixes into spaces branch
- **spaces:** Merge the deploy type-check fix into spaces branch
- **spaces:** Merge the Agents start-box fixes into spaces branch
- **spaces:** Merge the launcher, top bar, Agents and Library visual cases into spaces branch
- **spaces:** Merge the live-look 2 fixes (team list, tenant name, quiet 403 reads) into spaces branch
- **spaces:** Agents session rows follow a run as it starts and ends
- **spaces:** The open Agents session's row reads Running from the send
- **chat:** Stop also cancels the run on the server
- **spaces:** Read the Agents statuses again when Stop's cancel answers
- **spaces:** Show a chat just left on the launcher and save the place of a slow Space
- **spaces:** A new Agents conversation must not reopen an old chat
- **spaces:** Agents page draws once per tab close, so the 45-close tab test runs in time
- **agents:** Retry gives a new reply, focus returns after approvals, two result cards per row
- **agents:** Keep the start box's text box when the chat runtime turns ready
- **spaces:** A launcher tile's new conversation stays local until the first send
- **chat:** A Retry sends the question when the server lacks it
- **spaces:** Name the platform-admins role as the spaces flag owner

### Refactoring

- **tenants:** Remove tenant flags that nothing reads
- **tenants:** Rename tenant feature flags to settings and enforce API keys off
- **schema:** Govern metadata writes by schema blocks and rebuild the block model

### Documentation

- **release:** Write release notes in plain language and keep noise out of them
- Remove internal tracking ids from public sources
- **infra:** Say what ConfigOverrides covers and what beats it
- **openwiki:** Re-anchor the container-node build claim and refresh the documentation map

### Maintenance

- Merge the mypy lint fixes
- Merge the pkg lint fixes
- Merge the sqs lint fixes
- Merge the fe lint fixes
- Run the same lint tools and versions in CI as in the hooks
- Remove backfill scripts and unused temporal module
- Remove unused camelCase permissions migration script
- **config:** Merge the release flag frontend into feat/release-flags
- **tenants:** Merge the tenant settings frontend into feat/tenant-settings
- **infra:** Remove the deprecated CloudFront -c context keys
- Merge W1 copy engine checksums and copy checksum tag
- Merge W2 webhook endpoint profiles gcs_pubsub and azure_event_grid
- Merge W3 assets source root, Original location and source facts location
- Merge W4 connectors domain landing bucket, setup and storage trait
- Merge W3B asset read returns the Original only when asked
- Merge W1B crc32c verified by combining part checksums
- Merge W5B setup routes, awaiting_setup rules and sync mode
- Merge W5A landing plan, provisioner, endpoint and infra grants
- Merge W6 web app setup panel, count panel and Original location
- Merge W5C landing wiring, kept bucket type and the step 1 end-to-end test
- Merge S2A Box 2.0.0 on the landing shape and the copy target removal
- Merge S2F Box web app on the landing shape
- Merge S3A Google Cloud Storage worker and the shared copying-worker core
- Merge S3T Google customer Terraform template
- Merge S4W Azure Blob worker and type
- Merge S4P Azure platform parts
- Merge S4T Azure customer ARM template
- Merge S4F Azure web app setup
- Merge S5W setup key worker action
- Merge S5P setup key route
- Merge S5F setup key web app
- **infra:** Remove the CloudWatch dashboards to cut their cost
- **ci:** Add S1 CI gates, policy size guards and weekly security scans
- **spaces:** Merge feat/spaces-phase1 into the Space preferences branch
- **spaces:** Merge the Spaces branch into the strings branch
- **spaces:** Merge the pipeline's documentation map fix
- **spaces:** Take the shell, launcher and Console gate in
- **spaces:** Take the SDK, the shell and the launcher in
- Join the Agents chat view branch into the Agents interface redo
- Merge feat/spaces-phase1 into the merge of main
- S3 dead code and internal-route cleanup (Q1-Q9)

## [2.0.0-beta.3] — 2026-12-15

### Fixes

- **release:** Fix the wording of one beta.2 release note entry so it can be published

## [2.0.0-beta.2] — 2026-12-15

### ⚠ Breaking changes

Most of these come from one change: the platform's S3 buckets were consolidated from 27 to 14, and wildcard grants on platform buckets were removed. Deploy to a fresh environment. Nothing is migrated.

**Storage and buckets**

- **infra:** The seven old buckets and the `INFRASTRUCTURE_BUCKET` environment variable of the sync engine and processor are gone. Fresh deploys create a `reports` bucket.
- **infra:** The layer-artifacts, connector-artifacts, node-lambda-artifacts and nodes-content buckets, and their SSM bucket parameters, are gone. Read the artifacts bucket name from `/{prefix}/{env}/artifacts/bucket-name`.
- **backend:** Satellite artifact buckets are named `{prefix}-{env}-artifacts-{account}-{region}`, and location code keys start with `layers/`. Re-provision satellites instead of reusing connector-artifacts buckets.
- **infra:** The media-assets bucket and the `/mediaconvert/output-bucket-name` parameter are gone. Use the uploads bucket.
- **infra:** The pipeline data bucket and its SSM paths are renamed. The environment variable `PIPELINE_DATA_BUCKET` is now `RUNTIME_DATA_BUCKET`. Redeploy.
- **uploads:** Asset uploads land under `user/`, not `assets/`. The core registration handoff, `managed:media-assets` and `MEDIA_ASSETS_BUCKET` are gone. Use the uploads bucket and its connector. Node layers no longer know `managed:media-assets` or `MEDIA_ASSETS_BUCKET`, and nodes write to the pipeline data bucket.
- **uploads:** A single-part PUT must send the `x-amz-tagging` header returned by the presign response. Use the headers from that response.
- **agents:** Agent run store keys move from `runs/` to `agent-runs/`. The agent-runs bucket and its SSM paths are gone. Redeploy. Nothing is migrated.
- **models:** The models async-output bucket is removed and its keys moved. `MODELS_ASYNC_OUTPUT_BUCKET` now names the runtime-data bucket. Redeploy.
- **webhooks:** The webhook-bodies bucket is removed. `S3BodyStore` needs `WEBHOOKS_BODY_KMS_KEY_ARN` to write.
- **infra:** Because the buckets and their environment variables are renamed and merged with no data migration, deploy to a fresh environment.

**Permissions**

- **infra:** Roles can no longer read other platform buckets (infrastructure, reports, artifacts, display) through a wildcard. Name the bucket and prefix in a separate statement.
- **infra:** MediaConvert and router grants are narrowed. They write only under `executions/`. MediaConvert can no longer read other platform buckets, so sources must come from those prefixes or from a connector bucket.
- **connectors:** A connector can no longer be created on a platform bucket other than the managed intake bucket. Roles created before this change keep their policy until the next refresh. Re-run the provisioning refresh.
- **pipelines:** Pipeline roles lose access to other platform buckets, and lose write access to the uploads and package prefixes. Redeploy. A deploy worker without `PLATFORM_BUCKET_ARN_TEMPLATE` cannot create pipeline roles.
- **models:** Models roles lose read access to other platform buckets, so model inputs must sit under the allowed prefixes. Model runtime roles lose access to other buckets in the account. Redeploy.

**API and code**

- **connectors:** `ConnectorProvisioner.provision_connector` no longer takes `inventory_destination_bucket` and no longer returns `inventoryConfigId`. The `s3_inventory_config` runtime resource type is gone. Nothing to do unless you called it; no built-in caller used the report.
- **users:** `POST /users` and `PATCH /users/{id}` accept camelCase keys only (`givenName`, `familyName`, `tenantId`).

**Entities**

- **entities:** The `portrays` relationship type is withdrawn, and `person.identityKind` no longer accepts `fictional_character` or `animated_character`. Create `character` entities and link the people or assets that play them with `depicts`. See *Required actions* above.

### Features

- **connectors:** A Box connector, with sign-in through OAuth, per-type webhook profiles, webhook mode, root-folder sync and a detail page. It reports setup progress step by step while it is created, and shows an admin notice when an integration's sign-in is lost. It also handles deletes, unwatching and late retries, and updates assets faster.
- **connectors:** S3 connector 1.1.0 and TAMS connector 1.1.0, which declares the events it publishes. Connector creation is asynchronous, with live progress, and connectors are hardened against failures. A shared copy engine moves large files in resumable parts.
- **models:** Self-host image, video and upscaling models on SageMaker instance pools. Adds the SeedVR2 7B upscaler, keeps audio in upscales, adds an upscale screen in the web app, and fails no-GPU creates sooner.
- **collections:** A redesigned collections feature with hierarchy, saved-match rules, covers, favorites, sharing with users and teams, a tree and detail view, and an access view that decides who may see what. A deleted tenant's collections, assets, connectors and notifications are erased.
- **entities:** Provenance appears in one readable panel, and entity page layout is fixed. Story places and characters map to the places and people that played them.
- **entities:** Organizations and topics get a designed page, and every entity type uses one page layout.
- **network:** Optional VPC endpoints, with network documentation.

### Fixes

- **cicd:** Stop the pipeline source download failing on a SIGPIPE race.
- **layers:** Stop the connector layer build failing on a SIGPIPE from tar.
- **search:** Return images and audio from semantic search, and use a minimum similarity slider.
- **connectors:** Honor `prefixFilter` in sync, and count skipped objects.
- **prompts:** Keep the whole value typed into an empty prompt slot.
- **canvas:** Save the setting the assistant clears instead of the old value.
- **agents:** Point the assistant at chat models for image analysis.
- **auth:** Let the assistant search pipeline templates.
- **nodes:** Take a planned window's rate and span from the plan in extract-frames.
- **indexes:** Say why a content index was refused for capacity, and allow four times the shards per heap in the capacity guard.
- **extensions:** Use generic example names in load-output tests and presets.
- **erasure:** Erase a deleted tenant's assets, connectors and notifications.
- **entities:** Play live-source assets in the feature header player.
- **models:** Let `seedvr-serving` start with the platform's staged bundle manifest. Make the upscale screen usable: asset menu, picker, source file and saving.
- **infra:** Place a two-zone OpenSearch domain in exactly two subnets. Let an environment deployed before the collections redesign update in place.
- **pipelines:** Route video MediaConvert cannot read through a ProRes mezzanine. Make a run readable in the list, the run panel, the canvas and the run chain. Stop one pipeline name showing several times in the Execution History filter.
- **deprovision:** Sweep legacy inventory rows, and count a deleted bucket as absent.
- **deploy:** Sign the post-deploy check with a caller proof, and hide it in logs.
- **ci:** Run contract consumers on main, and resync the TAMS contract copies.
- Batch fixes from code triage and live validation, including six fixes to bring v1 behavior to parity and a pinned ffprobe major version.

### Refactoring

- **pipelines:** Rework the pipeline run views. Decide run ownership by lookup, and group runs by pipeline lineage.
- **infra:** Consolidate S3 buckets from 27 to 14, and keep wildcard grants off platform buckets.

### Documentation

- Decision record for the cross-domain data-access refactor.
- Deploy-validation guides and collections domain documentation.

### Maintenance

- Planning labels removed from comments, docs and tests, and the AWS Guidance solution id added.
- Test fixes: the remote-copy tests serialize their table calls, and the visual tests wait for the asynchronous connector create, open node panels reliably, share a collection through its grant route, and name the confirm dialog by its title.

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
