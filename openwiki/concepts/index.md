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
* [Network connectivity matrix](network/connectivity-matrix.md) - Every network path in the platform with its source, destination, protocol, port, route and the control that allows it.
* [Existing VPC mode](network/existing-vpc.md) - What changes when Media Lake deploys into a customer VPC, the deploy-time network checks and the egress the customer network must allow.
* [Internet egress](network/internet-egress.md) - What still needs internet access from the VPC when every VPC endpoint is turned on, and what removing that need would take.
* [Network overview](network/overview.md) - How Media Lake is wired at the network level, with an index of the VPC, security group, port and traffic flow pages.
* [Private deployment](network/private-access.md) - One switch, network.private_deployment, that takes the REST API and the web UI off the public internet together, what it builds, and what stays public.
* [Network review notes](network/review-notes.md) - Network questions raised in a deployment review, each traced to its cause in code.
* [Security groups and ports](network/security-groups-and-ports.md) - Every security group, its inbound and outbound rules, and every port in use.
* [Network traffic flows](network/traffic-flows.md) - One diagram per network flow, with the protocol and port on every arrow.
* [VPC and subnets](network/vpc-and-subnets.md) - The VPC, its subnets, route tables, gateways and VPC endpoints, and what runs in each subnet tier.
* [Node Middleware Multi-Runtime Contract (Observed)](node-middleware.md) - Media Lake pipeline nodes run through Python or JavaScript middleware packages.
* [Persistence and Projection Planes (Observed)](persistence-projection-planes.md) - Domain CDK constructs create multiple DynamoDB tables, not one universal single-table model.
* [Pipeline Replay, Reuse and Playback (Observed)](pipeline-replay-playback.md) - Digest-based step reuse, replay pointers, playback records, and cross-pipeline artifact reuse.
* [Provenance stamps (who and what produced a version)](provenance.md) - One provenance stamp per artefact version, recorded by the owning service, with model and prompt attribution only for verified pipeline or agent runs.
* [Satellite Region Control Plane (Observed)](satellite-regions.md) - Satellite-region provisioning and health across Config, Connectors, Pipelines, and cross-account resources.
* [shared_utilities Layer Surface (Observed)](shared-utilities.md) - The 63-module shared-utilities Lambda layer: API, event, HTTP, tenancy, resilience, registry, and satellite helpers.
* [Tenant Scoping and Shared System Partitions](tenancy.md) - Tenant-scoped keys, request context, shared system partitions, and current enforcement gaps.
