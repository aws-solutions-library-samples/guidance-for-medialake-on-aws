# Platform Concepts

* [API Runtime Contract (Observed)](api-runtime.md) - Python APIs use AWS Lambda Powertools APIGatewayRestResolver.
* [Authentication and Authorization (Observed)](authentication-authorization.md) - The API Gateway custom authorizer tries three strategies in order: JWT, IAM and API key.
* [Backend Layout and Layering (Observed State)](domain-layering.md) - Observed Python service layering across API, domain, infrastructure adapters, workers, and domain Lambda layers.
* [Entity Graph Contract and Projections](entity-graph.md) - Entity graph schema and projections for entities, relationships, provenance, and searchable graph views.
* [Error contract: node error classes](error-classes.md) - The six node error classes (throttled, transient, timeout, permanent, contract, credential) shared by the node middlewares, the ASL retry/catch generator and the step dead-letter disposition; verified against the JSON contract and its consumers.
* [Service Communication Architecture (Observed State)](event-driven-architecture.md) - The codebase uses a hybrid communication model.
* [Frontend Architecture (Observed State)](frontend-architecture.md) - The frontend is a React 19 / TypeScript 5.9 SPA built with Vite 7 and Tailwind 4.
* [geoPoint Field Type (Observed Contract)](geo-point-field-type.md) - The geoPoint schema field type, its latitude/longitude contract, and its frontend rendering support.
* [Infrastructure Architecture (Observed CDK Graph)](infrastructure-architecture.md) - CDK stack hierarchy, Lambda factory profiles, SSM contracts, FGAC roles, naming, and deployment gates.
* [Metadata Versioning and Projection (Observed)](metadata-versioning.md) - Verified routes include metadata read/write, namespace versions, diff, promote and rollback.
* [Node Middleware Multi-Runtime Contract (Observed)](node-middleware.md) - Media Lake pipeline nodes run through Python or JavaScript middleware packages.
* [Persistence and Projection Planes (Observed)](persistence-projection-planes.md) - Domain CDK constructs create multiple DynamoDB tables, not one universal single-table model.
* [Pipeline Replay, Reuse and Playback (Observed)](pipeline-replay-playback.md) - Digest-based step reuse, replay pointers, playback records, and cross-pipeline artifact reuse.
* [Provenance stamps (who and what produced a version)](provenance.md) - One provenance stamp per artefact version, recorded by the owning service, with model and prompt attribution only for verified pipeline or agent runs.
* [Satellite Region Control Plane (Observed)](satellite-regions.md) - Satellite-region provisioning and health across Config, Connectors, Pipelines, and cross-account resources.
* [shared_utilities Layer Surface (Observed)](shared-utilities.md) - The 63-module shared-utilities Lambda layer: API, event, HTTP, tenancy, resilience, registry, and satellite helpers.
* [Tenant Scoping and Shared System Partitions](tenancy.md) - Tenant-scoped keys, request context, shared system partitions, and current enforcement gaps.
