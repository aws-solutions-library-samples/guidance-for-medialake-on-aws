# Domain Services

* [Agents API](agents/api.md) - Every HTTP route of the agents service, with its inputs, response and a request example, generated from the route handlers.
* [Agent interrupts, actions and approvals](agents/approvals.md) - How a run pauses for approval, input or authorization, how a person decides, and how interrupts and actions expire and end.
* [Agents architecture](agents/architecture.md) - The components of the agents service, what triggers each worker, the stores it uses, and code-derived structural facts.
* [Agent cost facts and invocations](agents/cost.md) - How model usage becomes priced cost facts, how facts age from the hot tier to the cold tier, and how cost reports and invocation lists are read.
* [Agent delegations](agents/delegations.md) - How a running agent hands work to another agent as a child run, how the grant narrows, and how a child's pause reaches the person who can answer it.
* [Agents deployment](agents/deployment.md) - How the agents service is deployed, with its configuration, the API Gateway resources and service routes, caller proof, Region handling, AgentCore permissions and Transaction Search.
* [Agents events](agents/events.md) - The events the agents service publishes and consumes, how they are delivered, and which events have no emitter.
* [Agent gateway and MCP clients](agents/gateway.md) - How the AgentCore Gateway interceptor authorizes every tool call, shapes tool results, serves the inline player, and how external MCP clients and the Claude plugin use the same tools.
* [Interface agent runtime](agents/interface-agent.md) - How the deployable interface agent runs one Fabric run, streams it to the chat, loads skills and tools on demand, and keeps secrets out of its records.
* [MCP servers and tools](agents/mcp-servers.md) - How MCP servers are registered, validated, approved, probed and retired, how their tools are scanned and classified, and how credentials are held.
* [Agents](agents/overview.md) - The Agents service holds the registries and the run records of Media Lake's agents, and gates, bounds and records what an agent runtime does.
* [Agent policy, entitlements and effective tools](agents/policy.md) - How the tenant agent policy, entitlement restrictions, assignments and a chat's tool selection decide which models and tools a run may use.
* [Agent registry, deployments and model profiles](agents/registry.md) - How agents, immutable versions, deployments, runtime profiles and model profiles are stored and managed, and how the router picks a deployment.
* [Agent runs](agents/runs.md) - How a run starts, what a runtime ingests while it executes, how the run ends, and the timers and limits that bound it.
* [Agent chat sessions](agents/sessions.md) - How a chat session, its canonical message history, its model choice and its memory are stored and read.
* [Agent skills](agents/skills.md) - How skills and their immutable versions are created, imported, exported, owned and made available to agents and to the interface agent.
* [Agent workers](agents/workers.md) - What each agents worker does, what triggers it, and how events, queues, tiering and tenant erasure fit together.
* [Assets API](assets/api.md) - Every HTTP route of the Assets service, with its inputs, response and a request example, generated from the route handlers.
* [Assets architecture](assets/architecture.md) - The components of the Assets service, what triggers each worker, the stores it uses, and code-derived structural facts.
* [Assets data model](assets/data-model.md) - The records the Assets service stores, their keys and relationships, and where each record lives.
* [Assets delivery](assets/delivery.md) - How a caller turns an asset into bytes it can use, through resolution, previews, thumbnails, share links and player links.
* [Assets downloads](assets/downloads.md) - How a selection of assets, files and segments becomes a download, including restores from archive storage, zip assembly, clips and notifications.
* [Assets events](assets/events.md) - The events the Assets service publishes and consumes, how they are delivered, and generated examples.
* [Assets identifiers and producer-owned relationship sets](assets/identifiers.md) - How the Assets service stores the names other systems use for an asset, looks assets up by them, and lets a producer own a set of an asset's relationship edges.
* [Assets ingest and registration](assets/ingest.md) - How an object becomes an asset, how a repeat or a duplicate is decided, and how storage roots bound what a registration may name.
* [Assets lifecycle](assets/lifecycle.md) - The four lifecycle states of an asset, the commands that move it between them, holds, purge, and which writes each state allows.
* [Assets metadata](assets/metadata.md) - How an asset's metadata is stored in versioned namespaces, who may write it, how a write reaches production, and the limits that apply.
* [Assets](assets/overview.md) - The Assets service records what media exists, every copy of it, its metadata and segments, and how to deliver it.
* [Assets segments, marker bars and comments](assets/segments.md) - How timed and spatial segments are stored in versioned lanes, how a lane reaches production, review holds, crop plans, marker bars and comment threads.
* [Assets storage tiering](assets/storage.md) - How the Assets service classifies where a file's bytes sit, moves them to another storage class, retrieves offline bytes, and reports completion.
* [Assets representation versions](assets/versions.md) - How representation versions are created, ordered, retained and restored, and how a derivative records the source version it was made from.
* [Audit API](audit/api.md) - Every HTTP route of the Audit service, with its inputs, response and a request example, generated from the route handlers.
* [Audit architecture](audit/architecture.md) - The components of the Audit service, what triggers each worker, the stores it uses, and code-derived structural facts.
* [Audit events](audit/events.md) - The events the Audit service publishes, the events it records or consumes, and how each is delivered.
* [Audit](audit/overview.md) - The Audit service records every platform event with its emitter-declared semantics, serves the activity stream and its exports to administrators, applies retention, and verifies tenant erasure.
* [Auth API keys](auth/api-keys.md) - How the Auth service issues, lists, rotates and revokes tenant API keys, and how the authorizer validates one.
* [Auth API](auth/api.md) - Every HTTP route of the Auth API-key function, with its inputs, response and a request example, generated from the route handlers.
* [Auth architecture](auth/architecture.md) - The components of the Auth service, what triggers each function, the stores it uses, and code-derived structural facts.
* [Auth authorizer](auth/authorizer.md) - How the custom authorizer turns an authenticated principal into an allow or deny decision, an authorizer context and an audit record.
* [Auth events](auth/events.md) - The events the Auth service publishes, how they are delivered, and the events it consumes.
* [Auth](auth/overview.md) - The Auth service signs users in, authenticates and authorizes every API request, and issues and revokes API keys.
* [Auth sign-in and password reset](auth/sign-in.md) - How the Cognito user pool, its triggers and its clients sign people in and put tenant, team and permission claims into tokens, and how signed-out users reset a password.
* [Auth authentication strategies](auth/strategies.md) - How the custom authorizer identifies a caller as a gateway client, a user, a service or an API key.
* [Collections actions](collections/actions.md) - How a collection type configures actions in the toolbar, item menu and bulk bar, and how running an action checks the caller before it starts a pipeline or returns an in-app route.
* [Collections API](collections/api.md) - Every HTTP route of the Collections service, with its inputs, response and a request example, generated from the route handlers.
* [Collections architecture](collections/architecture.md) - The components of the Collections service, what triggers each worker, the stores it uses, how its functions are isolated, and code-derived structural facts.
* [Collections cover art](collections/cover-art.md) - How a collection's poster, banner and square covers are set from an asset, an upload or the automatic choice, how the caller is authorized before any byte is stored, and how replaced images are released.
* [Collections data model](collections/data-model.md) - The rows the Collections service stores, their keys and indexes, the fields of each row, how versions guard writes, and the two search indexes projected from the table.
* [Collections events](collections/events.md) - The events the Collections service publishes through its relay, the events it consumes, the realtime messages it pushes, and how each is delivered and kept idempotent.
* [Collections hierarchy](collections/hierarchy.md) - How collections nest, how a collection is created under a parent, how a move is checked and written, how descendants' paths are rewritten, and how children and ancestors are read.
* [Collections lifecycle](collections/lifecycle.md) - How a collection is soft-deleted, recovered and purged after 30 days, how deletions and membership changes elsewhere clean up items, owners and grants, and how a deleted tenant's data is erased.
* [Collections listing and favorites](collections/listing.md) - How the collection list is answered from the collections index and filtered by access on table rows, which filters and sorts exist, how favorites work, and how the indexer keeps the index current.
* [Collections items and ordering](collections/membership.md) - How assets, asset segments and entities become items of a collection, how inclusions and exclusions decide presence, how play order is kept, and how items are listed and looked up.
* [Collections](collections/overview.md) - The Collections service groups assets, asset segments and entities into named, nestable, shareable sets that people fill by hand or that rules fill automatically.
* [Collections rules](collections/rules.md) - How a collection rule is stored and registered as a saved match in Search, how hits, misses and backfills become item inclusions, and how a rule is synced, changed and deleted.
* [Collections sharing and access](collections/sharing.md) - How the Collections service decides what a caller may do on a collection, how grants, inherited access, tenant-wide grants and ownership transfer work, and how a move changes who can read.
* [Collections types](collections/types.md) - What a collection type holds, how the default type is created, how a type binds a Schema block that validates collection metadata, which item rules it enforces, and how types are managed.
* [Config API](config/api.md) - Every HTTP route of the Config service, with its inputs, response and a request example, generated from the route handlers.
* [Config architecture](config/architecture.md) - The components of the Config service, what triggers each function, the stores it uses, and code-derived structural facts.
* [Config events](config/events.md) - The events the Config service publishes and consumes, their payload fields, who publishes each, and how delivery behaves.
* [Config](config/overview.md) - The Config service stores platform and tenant settings, manages satellite regions, and authors the search profiles that the Search service executes.
* [Config platform settings](config/platform-settings.md) - The system settings, onboarding state and policy, and tenant theme policy that the Config service stores, with who may read and write each.
* [Config satellite provisioning](config/satellite-provisioning.md) - How the satellite manager provisions, synchronizes and decommissions a satellite region, the IAM limits it runs under, and the satellite-side workers.
* [Config satellite regions](config/satellites.md) - How the Config API registers, lists, updates, syncs, onboards and decommissions satellite regions, the records it stores for them, and their lifecycle states.
* [Config search profile validation](config/search-profile-validation.md) - The publish gate that turns a search profile and the tenant's activated bindings into a status, each reason it reports, and which reasons block publication.
* [Config search profiles](config/search-profiles.md) - How tenants author search profiles in Config, the profile model, its lifecycle and routes, the field catalog, and the binding projection that the publish gate reads.
* [Connectors API](connectors/api.md) - Every HTTP route of the Connectors service, with its inputs, response and a request example, generated from the route handlers.
* [Connectors architecture](connectors/architecture.md) - The components of the Connectors service, what triggers each function, the stores and queues it uses, and code-derived structural facts.
* [Azure Blob Storage connector](connectors/azure-blob.md) - How an Azure Blob Storage connector copies the blobs of one container into a landing bucket of its own, keeps the copy in step with Azure from Event Grid notices that are only hints, signs in with an AWS web identity token and no stored secret, skips the blobs it cannot copy with a named reason, and what the platform checks while the customer sets up their side.
* [Box connector](connectors/box.md) - How a Box connector copies the files of chosen Box folders (or the whole account) into a landing bucket of its own, keeps the copy in step with Box, reports what only Box knows to the asset, and what the platform checks when one is created or a folder is watched.
* [Connectors events](connectors/events.md) - The events the Connectors service and its Workers publish, the events and triggers it consumes, and how each is delivered.
* [Connector Explorer and Debug Console](connectors/explorer.md) - How operators browse a connected bucket, see whether an object registered, edit a connector's prefix lists, and trace one object's ingestion or the Worker's recent invocations.
* [Google Cloud Storage connector](connectors/gcs.md) - How a Google Cloud Storage connector copies the objects of one bucket into a landing bucket of its own, keeps the copy in step with Google from signed notices that are only hints, reports what only Google knows to the asset, and what the platform checks while the customer sets up their side.
* [Connector health and monitoring](connectors/health.md) - How the Connectors service scores connector health, samples queue depths, verifies delivery configuration on a schedule, and turns alarms into connector status.
* [Connector ingest](connectors/ingest.md) - How the S3 connector Worker turns a storage event into an asset registration, how it handles refusals and failures, and how first-part intake registers an upload before it completes.
* [Connector lifecycle](connectors/lifecycle.md) - How a connector record is created, changed, paused, resumed and deleted, how its storage identity is protected, and how each change reaches other services as an event.
* [Connectors](connectors/overview.md) - The Connectors service watches customer storage, provisions a Worker per connector, registers new objects with the Assets service, and reports connector health.
* [Connector provisioning](connectors/provisioning.md) - How the Connectors service builds and removes the AWS resources of a connector, in this account or a satellite, and how the role boundary caps each Worker.
* [Connector event routing](connectors/routing.md) - How a bucket's S3 events reach a connector's queue through an EventBridge rule or EventsV2 subscribers, and how routes are re-filtered when the event pattern changes.
* [Connector sync](connectors/sync.md) - How a full sync lists a connector's bucket with S3 Batch Operations, feeds the objects through a shared queue and consumer, records failures, and reports progress; and how a poll-shape connector's own worker runs and reports its sync instead.
* [Connector storage tiering](connectors/tiering.md) - How a connector opts into Media Lake-managed lifecycle rules, and how the Worker tags, copies, restores and retrieves objects on the Assets service's command.
* [Connector Worker versions and version retention](connectors/versions.md) - How Worker versions are built, published, upgraded and rolled back, and how a connector decides how many source versions of each asset the catalog keeps.
* [Dashboard API](dashboard/api.md) - Every HTTP route of the Dashboard service, with its inputs, response and a request example, generated from the route handlers.
* [Dashboard architecture](dashboard/architecture.md) - The components of the Dashboard service, the store it uses, how it is deployed, and code-derived structural facts.
* [Dashboard events](dashboard/events.md) - The events the Dashboard service publishes, the realtime notification it sends to a user's other devices, and how both are delivered.
* [Dashboard governance](dashboard/governance.md) - How the tenant standard and the platform default dashboards are written, versioned and seeded, and how their history is kept.
* [Dashboard layouts and widget definitions](dashboard/layouts.md) - The widget definition catalog, the size rules it sets, and the validation that every dashboard write passes.
* [Dashboard](dashboard/overview.md) - The Dashboard service stores personal dashboards and the tenant and platform dashboards that govern them, and resolves the dashboard each user sees.
* [Personal dashboards](dashboard/personal-dashboards.md) - How users create, change, copy, reset and delete personal dashboards, and how the default dashboard pointer and its shadow stay consistent.
* [Dashboard resolution](dashboard/resolution.md) - How the Dashboard service chooses the dashboard a user sees, how enforcement flags restrict customization, and how a governing update is signalled.
* [Deprovision architecture](deprovision/architecture.md) - The components of the Deprovision service, how the sweeper is triggered, the stores it reads, and code-derived structural facts.
* [Deprovision](deprovision/overview.md) - The Deprovision service deletes the AWS resources that Media Lake services create at runtime outside CloudFormation, when a deployment is deleted or an operator invokes it.
* [Deprovision resource types](deprovision/resource-types.md) - The runtime resource types the sweeper deletes, the order it deletes them in, the fields each type requires, and the services that write the registry rows.
* [Entities Activity, event outbox and relay](entities/activity.md) - How every entity write records an Activity row and its domain events in one transaction, how the relay delivers them, and how the Activity read route filters and pages.
* [Entities API](entities/api.md) - Every HTTP route of the Entities service, with its inputs, response and a request example, generated from the route handlers.
* [Entities architecture](entities/architecture.md) - The components of the Entities service, what triggers each worker, the stores it uses, its alarms and code-derived structural facts.
* [Entities browse, search and read plane](entities/browse.md) - How entity lists, search, facets and field filters are served from the search projection, how the page read plane and the type catalogs are projected, and how semantic search works.
* [Entities data model](entities/data-model.md) - The records the Entities service stores in its three DynamoDB tables, their keys, the sparse indexes, and the stores that project them.
* [Entities events](entities/events.md) - The events the Entities service publishes and consumes, how they are delivered, and which worker reacts to each.
* [Entities graph and vector projections](entities/graph.md) - How the entity graph in Neptune is synchronised and traversed, how identity resolution proposes merges, how lineage events are projected, and what the graph read route returns.
* [Entities person identity, faces and evidence](entities/identity.md) - How the service stores face vectors and evidence bindings, identifies a probe, mints identities from unattended runs, resolves observed people, and keeps appearance rollups.
* [Entities identity states, merge, Trash, purge and erasure](entities/lifecycle.md) - The identity state machines of an entity, merge and its redirects, the Trash and restore flow, and the purge saga that erases an entity and its projections.
* [Entities metadata, location and key art](entities/metadata.md) - How entity metadata is validated and versioned, how the location edit, place lookup and map proxy work, and how curated key art is stored and resolved.
* [Entities story places, characters and depictions](entities/narrative.md) - How the Entities service models story places and characters apart from the real places and people that stand in for them, links them with the depicts relationship, derives depictions from production scenes, and imports OMC-JSON.
* [Entities](entities/overview.md) - The Entities service records the people, places and other things that media is about, how they relate to each other and to assets, and the identity evidence that ties them to what appears on screen.
* [Entity views](entities/views.md) - The entity-views API for authoring, publishing, resolving and re-validating the view definitions that shape how an entity type's page renders.
* [Entities writes, links and batches](entities/writes.md) - How entity writes are validated, committed and made idempotent, including create, update, typed links, the primary asset, the batch API and pipeline write authority.
* [Indexes API](indexes/api.md) - Every HTTP route of the Indexes service, with its inputs, response and a request example, generated from the route handlers.
* [Indexes architecture](indexes/architecture.md) - The components of the Indexes service, what triggers each function, the stores it uses, and code-derived structural facts.
* [Per-tenant content indexes](indexes/content-indexes.md) - How the Indexes service creates, maps, announces and erases each tenant's assets, entities and vectors indexes, and how it lists them beside the registry records.
* [Indexes events](indexes/events.md) - The events the Indexes service publishes and consumes, how they are delivered, and which defined events no code publishes.
* [Indexes](indexes/overview.md) - The Indexes service keeps the registry of search indexes, vector indexes and vector routes, provisions the physical indexes, and is the single path for writing and querying embedding vectors.
* [Search indexes](indexes/search-indexes.md) - How the Indexes service records a search index, provisions and removes its physical index asynchronously, and moves it between lifecycle statuses.
* [Vector data](indexes/vector-data.md) - How the Indexes service writes, deletes and queries embedding vectors through a route alias, how it validates a batch, and how tenants are kept apart in a shared index.
* [Vector indexes](indexes/vector-indexes.md) - How the Indexes service declares, names, revises and retires vector indexes, the vocabularies that classify them, and the system declarations seeded at deploy time.
* [Vector routes](indexes/vector-routes.md) - How the Indexes service maps a logical alias or selector onto physical vector indexes, resolves a selector to one route, and repoints a route without changing its callers.
* [Integrations API](integrations/api.md) - Every HTTP route of the Integrations service, with its inputs, response and a request example, generated from the route handlers.
* [Integrations architecture](integrations/architecture.md) - The components of the Integrations service, what triggers each function, the stores it uses, its IAM boundary, and code-derived structural facts.
* [Integration credentials](integrations/credentials.md) - How the Integrations service creates, validates, stores, masks, updates, deletes, resolves and reveals the credentials of an integration.
* [Integrations events](integrations/events.md) - The events the Integrations service publishes, which code emits each one, and how they are delivered.
* [Integration OAuth sign-in](integrations/oauth-sign-in.md) - How a user signs in to an OAuth 2.0 authorization-code provider such as Box from the web app, how state and PKCE protect the flow, and what is stored.
* [Integrations](integrations/overview.md) - The Integrations service stores the credentials Media Lake uses to reach external systems, controls who can resolve them, and registers the external state machines a pipeline may start.
* [Integration rotation and token refresh](integrations/rotation.md) - How credentials rotate, how the rotation schedule and reminders work, and how the token refresh worker renews OAuth access tokens.
* [External state machine targets](integrations/sfn-targets.md) - How the Integrations service registers external Step Functions state machines, discovers the state machines of the account, and maintains the IAM role that pipelines assume to start them.
* [Me API](me/api.md) - Every HTTP route of the Me service, with its inputs, response and a request example, generated from the route handlers.
* [Me architecture](me/architecture.md) - The components of the Me service, what triggers each function, the stores it uses, its IAM boundary, and code-derived structural facts.
* [Me events](me/events.md) - The events the Me service publishes and consumes, how they are delivered, and how the erasure worker handles deletion events.
* [Me lists](me/lists.md) - How the Me service stores and serves favorites, recent assets, search history and saved searches, including pagination, caps, expiry and validation.
* [Me](me/overview.md) - The Me service stores what a person chooses about how they use the product, which is their settings, favorites, recent assets, search history, saved searches, per-Space preferences and the last-used Space.
* [Me settings](me/settings.md) - How the Me service stores, validates, defaults and concurrently updates the appearance, localization and onboarding settings of a person.
* [Media API](media/api.md) - Every HTTP route of the Media service, with its inputs, response and a request example, generated from the route handlers.
* [Media architecture](media/architecture.md) - The components of the Media service, how a signature is produced and how the signing key is provisioned, with code-derived structural facts.
* [Media](media/overview.md) - The Media service signs the CloudFront cookies and URLs that authorize a tenant's browser to read managed media, and provisions the signing key.
* [Models API](models/api.md) - Every HTTP route of the Models service, with its inputs and response, generated from the route table and the route handlers.
* [Models architecture](models/architecture.md) - The components of the Models service, what triggers each worker, the stores it uses, and code-derived structural facts.
* [Models async jobs](models/async-jobs.md) - The queue, workers, leases, poll generations, deadlines, sweeper, dead-letter consumer and provider-task runner that execute long model invocations.
* [Models AudioShake provider](models/audioshake.md) - How the Models service calls AudioShake for stem separation, diarization, music detection and identification, and lyric transcription and alignment, and how the audio analysis pipeline nodes use it.
* [Models catalog](models/catalog.md) - Providers, provider models, aliases, catalog synchronization, derived capabilities, access states and the model search index.
* [Models data model](models/data-model.md) - The tables of the Models service, their keys, records, retention and the sweep index, plus the runtime control-plane table.
* [Models events](models/events.md) - The events that the Models service publishes and consumes, how they are delivered and which domains subscribe to them.
* [Models invocation history](models/invocation-history.md) - The three tiers that hold invocation records, the stream consumers that feed them, the read route that ladders across them, and cold-tier retention.
* [Models invocation](models/invocation.md) - The invocation routes of the Models service, the shared invocation pipeline, request validation, idempotency, structured output checking and saving generated media.
* [Models](models/overview.md) - The Models service catalogs AI providers and models, invokes them for every other service, runs long invocations as queued jobs, records usage and cost, and manages self-hosted runtime models.
* [Models policy and routing](models/policy-and-routing.md) - How the Models service resolves a model reference, evaluates the tenant policy, orders alias routes, picks a Bedrock inference profile and keeps a pinned Region in the deployment's geography.
* [Models pricing and cost](models/pricing-and-cost.md) - How the Models service measures usage, prices it with rate cards, resolves AWS Price List rates, aggregates cost and serves rates to other domains.
* [Models providers](models/providers.md) - The provider adapters of the Models service, the TwelveLabs, Bedrock Pegasus, Meta, ElevenLabs, fal and Higgsfield integrations, and the safe fetch rules for untrusted URLs.
* [Models runtime control plane](models/runtime-models.md) - How self-hosted runtime models are installed, upgraded and removed, the sources, drivers and serving profiles they use, the Hugging Face import flow and the API routes of the control plane.
* [Models runtime operations](models/runtime-operations.md) - Locations, placement policies, previews and rollouts, the workers and state machines of the runtime control plane, reconciliation, status delivery and alarms.
* [Nodes API](nodes/api.md) - Every HTTP route of the Nodes service, with its inputs, response and a request example, generated from the route handlers.
* [Nodes architecture](nodes/architecture.md) - The components of the Nodes service, what triggers each worker, the stores it uses, and code-derived structural facts.
* [Node blocks](nodes/blocks.md) - How the Nodes service stores, derives, saves, updates and deletes blocks, the named subgraphs that a pipeline author places on the canvas as one unit.
* [Nodes catalog](nodes/catalog.md) - How the Nodes service stores node definitions and versions, derives configuration schemas, lists and searches nodes, validates configuration, reports updates and retires versions.
* [Nodes events](nodes/events.md) - The events the Nodes service publishes, when each is published, how they are delivered, and which services consume them.
* [Nodes](nodes/overview.md) - The Nodes service is the catalog of pipeline nodes, their versions, presets and blocks, and the service that validates node configuration and reports available updates.
* [Node presets](nodes/presets.md) - How the Nodes service stores, versions, searches and governs node presets of the system, platform and tenant origins.
* [Nodes catalog seeding](nodes/seeding.md) - How the catalog seeder loads shipped nodes, presets, blocks and retirements into the Nodes service, when it runs, and what fails a deploy.
* [Notifications API](notifications/api.md) - Every HTTP route of the Notifications service, with its inputs, response and a request example, generated from the route handlers.
* [Notifications architecture](notifications/architecture.md) - The components of the Notifications service, how each function is triggered, the stores it uses, and code-derived structural facts.
* [Notifications bridges](notifications/bridges.md) - How the bridge functions consume events from other services, decide who to notify, and hand each notification to the delivery path.
* [Notifications delivery](notifications/delivery.md) - How one notification is filtered by preferences, stored exactly once, routed to channels and pushed in realtime, and how an administrator sends one to another member.
* [Notifications events](notifications/events.md) - The events the Notifications service consumes and publishes, and how the service receives them.
* [Notifications inbox](notifications/inbox.md) - How a user lists, counts, reads and dismisses notifications, and how preferences and topic subscriptions behave.
* [Notifications](notifications/overview.md) - The Notifications service turns events from other services into a per-user inbox and a realtime push, and exposes the inbox, preferences and topic subscriptions through an HTTP API.
* [Permissions API](permissions/api.md) - Every HTTP route of the Permissions service, with its inputs, response and a request example, generated from the route handlers.
* [Permissions architecture](permissions/architecture.md) - The components of the Permissions service, what triggers each worker, the stores it uses, and code-derived structural facts.
* [Permissions events](permissions/events.md) - The events the Permissions service publishes and consumes, how they are delivered, and which worker handles each.
* [Pipeline and metadata grants](permissions/grants.md) - The per-action pipeline grants and metadata grants that a permission set carries, how the service validates them, and how it verifies that a metadata namespace exists.
* [Permissions](permissions/overview.md) - The Permissions service stores each tenant's permission sets, assigns them to users, teams and roles, and resolves the permissions each principal holds.
* [Permission sets](permissions/permission-sets.md) - How the Permissions service creates, validates, updates, archives and restores permission sets, assigns them to users and teams, and protects the system sets.
* [Provisioning and seeding](permissions/provisioning.md) - How the Permissions service seeds the system permission sets at deploy time, re-applies them to existing tenants, and provisions a new tenant and its first administrator.
* [Assignment and resolution](permissions/resolution.md) - How permission sets are assigned to principals, how the resolve worker computes each principal's permissions, and how the token path reads the result.
* [Pipelines API](pipelines/api.md) - Every HTTP route of the Pipelines service, with its inputs, response and a request example, generated from the route handlers.
* [Pipelines architecture](pipelines/architecture.md) - The components of the Pipelines service, what triggers each worker, the stores it uses, and code-derived structural facts.
* [Asynchronous node jobs](pipelines/async-jobs.md) - How a node waits for an external job, how the completion router correlates an event with the paused step, and how the sweeper fails or keeps alive pending jobs.
* [Pipeline authoring](pipelines/authoring.md) - How a pipeline is created, edited, versioned, promoted, renamed, cloned, paused and deleted, and how access to one pipeline is decided.
* [Pipelines data model](pipelines/data-model.md) - The tables, key layouts and record families of the Pipelines service, and the indices and cold tier that project them.
* [Pipeline deployment](pipelines/deployment.md) - How the deploy worker turns a definition into a state machine, node functions, roles, trigger rules and queues, and how it undeploys, tests and adopts node patches.
* [Pipelines events](pipelines/events.md) - The events the Pipelines service publishes and consumes, how each is delivered, and a generated example.
* [Pipeline executions](pipelines/executions.md) - How executions and steps are recorded, projected, archived and read, and how Resume, Re-run, batch retry and abort act on them.
* [Node behaviours that shape pipelines](pipelines/node-behaviours.md) - The node runtimes the service provisions, and how the streaming transcode, wait-for-ingest, partial media info, social reframing and diarization nodes behave inside a pipeline.
* [Pipelines](pipelines/overview.md) - The Pipelines service stores pipeline definitions, deploys each one as a Step Functions state machine, starts and records executions, and groups manual launches into run groups that settle once.
* [Execution playback](pipelines/playback.md) - The journal-first record of canonical execution events, the current-state document, the coverage check, the two read routes and the recovery tools.
* [Run groups and batch settlement](pipelines/run-groups.md) - How one manual launch on many subjects becomes a run group, the order of the creation checks, how the group settles into BatchSettled once, and how a batch-settled trigger reacts.
* [Step failures, the step DLQ and auto-redrive](pipelines/step-failures.md) - How the compiled state machine retries failures by error class and ends the run at the failed node, how a failed step becomes a dead-letter record, and how the redrive worker resumes or escalates it.
* [Pipeline triggers and execution starts](pipelines/triggers.md) - How events, manual requests, Re-runs and run groups become executions, how compound triggers decide a start, and how the trigger worker limits concurrency and chains.
* [Pipeline validation](pipelines/validation.md) - The checks that run on a pipeline definition at save, at validate and at deploy, and the error codes they return.
* [Platform Ops API](platform_ops/api.md) - Every HTTP route of the Platform Ops service, with its inputs, response and a request example, generated from the route handlers.
* [Platform Ops architecture](platform_ops/architecture.md) - The components of the Platform Ops service, what triggers each function, the stores it uses, and code-derived structural facts.
* [Platform Ops cost reads and reconciliation](platform_ops/cost.md) - How the service reads deduplicated cost across publishing domains, and how the scheduled reconciler compares computed spend with the AWS bill and publishes the drift.
* [Platform Ops DLQ escalation](platform_ops/dlq-escalation.md) - How the DLQ escalator records every dead-lettered message in the failed-message store, which fields it recovers, and how the store keys and converges items.
* [Platform Ops DLQ inbox](platform_ops/dlq-inbox.md) - How operators list, group, replay and discard failed messages, the states a failed message moves through, and the rules that refuse an action.
* [Platform Ops events](platform_ops/events.md) - The events the Platform Ops service publishes and the services that react to them.
* [Platform Ops health observability](platform_ops/health.md) - How the service composes per-domain health bands, timelines, markers, queue inventory and self-tests from CloudWatch on request, and how it caches the result.
* [Platform Ops](platform_ops/overview.md) - The Platform Ops service shows operators the health of every service, keeps every dead-lettered message in an inbox they can replay or discard, reports cost and its drift from the AWS bill, and offers guarded consoles for OpenSearch, Neptune and S3 Vectors.
* [Platform Ops service consoles](platform_ops/service-console.md) - How the OpenSearch, Neptune and S3 Vectors consoles run presets and queries, which commands the guard refuses, and how each command is audited.
* [Prompts API](prompts/api.md) - Every HTTP route of the Prompts service, with its inputs, response and a request example, generated from the route handlers.
* [Prompts architecture](prompts/architecture.md) - The components of the Prompts service, what triggers each worker, the stores it uses, how it is deployed, and code-derived structural facts.
* [Prompt authoring](prompts/authoring.md) - The content model of a prompt (one body with typed variables, or a segmentation definition set), the template language, the draft and its optimistic lock, and validation.
* [Prompt catalog](prompts/catalog.md) - How prompts are created, named, referenced, listed, renamed, archived, restored and duplicated, and how name history is recorded.
* [Prompt compile and binding validation](prompts/compile.md) - How a published prompt version or a draft is rendered into the provider-neutral intermediate representation, and how a consumer's slot names are checked against a prompt.
* [Prompts events](prompts/events.md) - The events the Prompts service publishes and consumes, how they are delivered, and which contracts describe them.
* [Prompt output contracts](prompts/output-contracts.md) - How a prompt declares the shape of the answer, including segment definitions, schema bindings, transcript timelines, schema resolution and the cost gate.
* [Prompts](prompts/overview.md) - The Prompts service stores versioned prompt templates with typed variables, compiles a published version into a provider-neutral request, and records how each prompt is used.
* [Prompt usage and executions](prompts/usage.md) - How executions that other services report become raw records and daily rollups, and how the usage and execution routes read them.
* [Prompt versions and labels](prompts/versions.md) - Semantic versions computed from the prompt signature, publish, reference resolution, labels and update availability.
* [Reviews access rules](reviews/access.md) - Which permissions and object-level rules decide who may see and act on a review, and how the viewer capabilities report them.
* [Reviews annotations and comments](reviews/annotations.md) - How reviewers attach annotations to a review, how threaded comments and mentions work, and which writes the review's status and cycle allow.
* [Reviews API](reviews/api.md) - Every HTTP route of the Reviews service, with its inputs, response and a request example, generated from the route handlers.
* [Reviews architecture](reviews/architecture.md) - The components of the Reviews service, what triggers each worker, the stores it uses, and code-derived structural facts.
* [Reviews data model](reviews/data-model.md) - The keys, items and indexes of the reviews table, and the search projection built from it.
* [Reviews decisions](reviews/decisions.md) - How a decision is submitted, validated, replayed and finalized, how segment decisions aggregate, and how checklists, change requests and pipeline callbacks work.
* [Reviews events](reviews/events.md) - The events the Reviews service publishes and consumes, and who reacts to them.
* [Identity reviews](reviews/identity.md) - How identity naming and merge reviews carry typed payloads, which outcomes a reviewer may choose, which writes the service makes in the Entities service, and how erasure redacts review evidence.
* [Reviews lifecycle](reviews/lifecycle.md) - How a review is created, the statuses it moves through, how deadlines and timeouts apply, and how it is updated, resubmitted, cancelled or closed by a deleted asset.
* [Reviews](reviews/overview.md) - The Reviews service routes human review work through queues, claims, decisions, annotations and deadlines, and reports each outcome to the pipeline or agent that asked for it.
* [Reviews queues, filters and types](reviews/queues.md) - How queues, members, claims, Next, reassignment, saved filters, review types and the people directory work.
* [Schema API](schema/api.md) - Every HTTP route of the Schema service, with its inputs, response and a request example, generated from the route handlers.
* [Schema architecture](schema/architecture.md) - The components of the Schema service, what triggers each worker, the stores it uses, and code-derived structural facts.
* [Schema blocks](schema/blocks.md) - How blocks are created, edited, copied, deleted and governed: namespace, plane and scope, appliesTo and extension blocks, presentation, display-name history, status and instance-metadata configuration.
* [Schema platform catalog and crop lanes](schema/catalog.md) - How the seeded platform catalog is declared, written and changed, how tenants read it, and how reframe crop lanes are created.
* [Schema compilation, mappings and capabilities](schema/compilation.md) - How the service compiles a block major into an artifact, derives content-index mappings, and builds the capabilities document.
* [Schema data model](schema/data-model.md) - The records of the Schema service, how the schema table keys them, and how the platform catalog and the outbox are stored.
* [Schema design rules and retired concepts](schema/design-rules.md) - The schema rules that no other page states, the concepts that earlier schema documents described and the code no longer has, and the decision to leave probed facts unversioned.
* [Schema events](schema/events.md) - The events the Schema service publishes and consumes, how it delivers them, and which services react to them.
* [Schema fields](schema/fields.md) - The field registry: the value types, how a field is created and edited, its capability floor, and how a field becomes a search mapping.
* [Schema block versions and publishing](schema/lifecycle.md) - How a block version is drafted, published as a major, minor or patch, superseded, deprecated and archived, and the checks and events that each step runs.
* [Schema seeded narrative types and field summaries](schema/narrative-types.md) - The system entity types and relationship contracts the Schema service seeds for story places, characters and production locations, the endpoint pair and geo role model, the field summary on publish events and the OMC catalog fields.
* [Schema](schema/overview.md) - The Schema service defines the shape of metadata: fields, blocks and their versions, and the contracts that other services validate, index and search against.
* [Search API](search/api.md) - Every HTTP route of the Search service, with its inputs, response and a request example, generated from the route handlers.
* [Search architecture](search/architecture.md) - The components of the Search service, what triggers each worker, the stores it uses, and code-derived structural facts.
* [Search events](search/events.md) - The events the Search service publishes and consumes, how they are delivered and which handler reacts to each.
* [Search graph search](search/graph-search.md) - How POST /search/graph answers multi-hop questions over entities, relationships, assets and moments from a declarative plan.
* [Search](search/overview.md) - The Search service answers profile-driven content searches over assets, moments and entities, and owns the read models, caches and per-tenant providers that support them.
* [Search profiles](search/profiles.md) - How Search holds search profiles as a read model built from Config events, resolves and validates them at query time, and seeds the system default profile.
* [Search channels and field bindings](search/projections.md) - The three document kinds Search reads from a tenant's content indexes, how each channel identifier maps to a read alias, and how field bindings are derived from content index reconcile runs.
* [Search providers](search/providers.md) - The per-tenant Bedrock managed knowledge base that Search offers as an extra retrieval lane, its lifecycle, provisioning worker, source mirror and retrieval.
* [Search requests](search/query.md) - The request members, regimes, filters, sorting, paging, response shape, plan, capabilities, suggestions and telemetry of the Search API.
* [Search ranking](search/ranking.md) - How Search fuses channel rankings, weights channels with the intent router, caps rows per asset, reranks, orders by a field and caches the resulting ordering.
* [Search retrieval](search/retrieval.md) - How a search profile's channels retrieve candidates: the keyword grammar, lexical queries, vector lanes, moment merging, channel outcomes and the filters every lane carries.
* [Search rule documents](search/rules.md) - The rule document that a collection rule is written in, the rule field catalog at GET /search/rule-fields, how Search validates a rule and how a valid rule compiles to an OpenSearch query.
* [Search saved matches](search/saved-matches.md) - How Search stores a collection rule as a saved match, the registration and backfill routes, the per-tenant percolator index and its mapping, re-registration after a content-index reconcile, the backfill job that streams existing matches, and the per-tenant limit.
* [Teams agents service routes](teams/agents-service-routes.md) - The service-only read routes that the agents service calls instead of reading the teams table, and how they are authorized.
* [Teams API](teams/api.md) - Every HTTP route of the Teams service, with its inputs, response and a request example, generated from the route handlers.
* [Teams architecture](teams/architecture.md) - The components of the Teams service, what triggers each, the stores it uses, and code-derived structural facts.
* [Teams events](teams/events.md) - The events the Teams service publishes and consumes, and how they are delivered.
* [Teams lifecycle](teams/lifecycle.md) - How a team moves between active and deleted, what each state allows, and how a deleted tenant's teams are erased.
* [Teams](teams/overview.md) - The Teams service records a tenant's teams, their members and per-team administrators.
* [Templates API](templates/api.md) - Every HTTP route of the Templates service, with its inputs, response and a request example, generated from the route handlers.
* [Templates architecture](templates/architecture.md) - The components of the Templates service, what triggers each worker, the stores it uses, and code-derived structural facts.
* [Templates catalog](templates/catalog.md) - How the catalog is stored and browsed, how availability and environment gates decide what a tenant sees and can install, and how update availability is answered.
* [Templates events](templates/events.md) - The events the Templates service publishes and consumes, and how they are delivered.
* [Templates hydration and the shipped library](templates/hydration.md) - How deploy-time hydration installs shipped content into tenants, which entries are selected, how the reconciliation sweep works, and how shipped content is kept consistent.
* [Templates imports](templates/imports.md) - How an import is previewed, planned, executed by the state machines through the destination services, and recovered by retry, cancel, reactivation and rollback.
* [Templates installations](templates/installations.md) - How installations and shared installed resources record what a tenant runs, how an install resolves against them, how upgrade and uninstall reconcile with tenant edits, and how lineage and tenant erasure work.
* [Templates OMC Narrative Package and platform view upgrades](templates/omc-narrative-package.md) - What the OMC Narrative Package installs, the screenplay, script alignment and EDL pipelines it instantiates, the platform entity pages that ship beside it, and how a deploy upgrades platform-scope resources.
* [Templates](templates/overview.md) - The Templates service holds the catalog of shipped and authored templates and installs them into tenants through the owning services.
* [Templates publishing and authoring](templates/publishing.md) - How packages and standalone resources are published as immutable releases, and how internal templates are authored, versioned and retired.
* [Tenants API](tenants/api.md) - Every HTTP route of the Tenants service, with its inputs, response and a request example, generated from the route handlers.
* [Tenants architecture](tenants/architecture.md) - The components of the Tenants service, the stores and permissions it uses, and code-derived structural facts.
* [Capability delegation](tenants/delegation.md) - How the platform controls which tenant settings a tenant administrator may change, and how the gate enforces that control.
* [Tenants events](tenants/events.md) - The events the Tenants service publishes, their fields, how they are delivered, and which services react to them.
* [Tenant lifecycle](tenants/lifecycle.md) - How a tenant is created, configured, deactivated, suspended, reactivated and deleted, and how other services read its status and display identity.
* [Tenant membership and invitations](tenants/membership.md) - How users join, change role in, are suspended from and leave a tenant, how invitations work, and the rule that keeps an active administrator in every tenant.
* [Tenants](tenants/overview.md) - The Tenants service owns the tenant record, its lifecycle, its members and invitations, and the platform's delegation of tenant settings.
* [Uploads API](uploads/api.md) - Every HTTP route of the Uploads service, with its inputs, response and a request example, generated from the route handlers.
* [Uploads architecture](uploads/architecture.md) - The components of the Uploads service, what triggers each function, the stores it uses, and code-derived structural facts.
* [Uploads events](uploads/events.md) - The event the Uploads service publishes, the event it consumes to link an asset to an upload session, and how both are delivered.
* [Uploads](uploads/overview.md) - The Uploads service issues presigned upload URLs, tracks each upload as a session, controls who may upload to which target, and links a landed object back to the asset it became.
* [Upload sessions and presigning](uploads/sessions.md) - How an upload is validated, presigned, tracked as a session, completed, registered as an asset and aborted, and which contexts decide where the bytes land.
* [Upload targets, access and locations](uploads/targets.md) - How an upload is addressed to a connector or an alias, how the target's access mode and grants decide who may upload, and how recent and favorite locations are kept.
* [Users administration](users/administration.md) - How a tenant administrator and a platform operator create, list, change, disable, reset and delete users, and the errors each operation returns.
* [Users API](users/api.md) - Every HTTP route of the Users service, with its inputs, response and a request example, generated from the route handlers.
* [Users architecture](users/architecture.md) - The components of the Users service, what triggers each of them, the stores it uses, and code-derived structural facts.
* [Users tenant deprovisioning](users/deprovisioning.md) - How the Users deprovision worker erases the users data of a deleted tenant, deletes orphaned identities and acknowledges the erasure.
* [Users events](users/events.md) - The events the Users service publishes and consumes, how it delivers them, and which services react to them.
* [Users list read model](users/list-read-model.md) - How the tenant user list reads identity attributes mirrored onto membership rows, and how the service keeps the mirror consistent with Cognito.
* [Users](users/overview.md) - The Users service administers the people of a tenant over the identity provider and serves the signed-in person's profile, account, tenants and assistant context.
* [Users self-service identity](users/self-service.md) - The profile, account, tenant and assistant-context routes the Users service serves under /me for the signed-in person, and how it resolves tenant names and team names.
* [WebSocket transport architecture](websocket_transport/architecture.md) - The components of the WebSocket transport, what triggers each of them, the table it uses, and code-derived structural facts.
* [WebSocket transport events](websocket_transport/events.md) - The RealtimePublishRequested event that the WebSocket transport consumes, how it is buffered and delivered, and the frames it writes to connections.
* [WebSocket transport](websocket_transport/overview.md) - The WebSocket transport keeps authenticated browser connections open, authorizes channel subscriptions, and delivers realtime messages published by any service to the connections subscribed to their channels.
