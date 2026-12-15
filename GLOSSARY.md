# Media Lake v2

A multi-tenant media asset platform built as a modular monolith of domains, each deployed as its
own Lambdas behind one API Gateway. This glossary fixes the language used for how domains own data
and reach each other's data. Domain names and the concepts inside each domain are defined in
[`openwiki/domains/index.md`](openwiki/domains/index.md) and are not repeated here.

## Ownership

**Domain**:
A named module of the backend (Assets, Entities, Tenants, Search, …) with its own routes, workers,
code package and stores. The list is `openwiki/domains/index.md`.
_Avoid_: service (when the module is meant), bounded context

**Store**:
Any place a domain keeps data: a DynamoDB table, an S3 bucket or prefix, an OpenSearch index, a
Neptune graph, a queue, or an SSM parameter.
_Avoid_: table (when the general concept is meant), data store, database

**Owner (of a store)**:
The one domain that may read and write a store directly. Every store has exactly one owner.
_Avoid_: creating stack, provider

**Platform-owned store**:
A store on a short explicit list that no domain owns and every domain may use; the event bus and
platform Config settings are the candidates, and the list itself is still open.
_Avoid_: shared table, common store

**Platform kernel**:
The small shared library every Lambda may import: middleware, event publishing, the signed HTTP
client, the relay body and tenant key helpers.
_Avoid_: shared utilities, shared layer, grab-bag

**Neutral library**:
A shared library that owns no store and knows no domain's keys, used by at least two domains that
have no natural owner for it. Governed metadata is the first.
_Avoid_: common module, helper package

## Published parts

**Contract (published part)**:
The part of a domain any other domain may import: its types, event schemas and typed client. The
contract is the domain's interface for other domains.
_Avoid_: public API, SDK

**Allowed direct reader**:
The one place permitted to read another domain's store directly: Search, over the Assets and
Entities OpenSearch indexes under the owner→Search contract. No other domain, and nothing on the
authorization path, reads another domain's store.
_Avoid_: privileged reader, trusted caller, read module

**Declared route authorization**:
The capability, Cedar resource type and scope a route states on its own handler, from which the
route table, service ceilings and OpenAPI are generated.
_Avoid_: route permissions table, route table entry, hand-written route map

## Reaching another domain's data

**Local copy**:
A domain's own store holding facts about another domain's data, kept current by consuming that
domain's events (event-fed). The default way to read another domain's facts.
_Avoid_: cache, replica, mirror, read model

**Signed owner call**:
A synchronous SigV4-signed HTTP request from one domain to the owner's API route, used when the
current owner state or read-your-writes is required.
_Avoid_: service call, internal API call, cross-domain read

**Relay (stream-to-event)**:
The single reader of an owner table's DynamoDB stream, which turns records into domain events on
the event bus.
_Avoid_: stream consumer, dispatcher, pipe, outbox worker

## Authorization

**Authorization projection**:
The Auth-owned table of principal rows and resource rows, fed by relays from Permissions, Tenants,
Teams and the resource owners, that the API authorizer, pre-token-generation and WebSocket checks
read and nothing else does.
_Avoid_: auth cache, attribute cache, read model, authorizer table

**Principal row**:
The authorization-projection row for one user in one tenant: resolved role, merged grants,
admin-team ids and permission claims, stamped with the source event version.
_Avoid_: user record, grants row, session row

**Resource row**:
The authorization-projection row for one resource: its platform-core authorization attributes,
shares and runtime authorization attributes, stamped with the source event version.
_Avoid_: resource attributes, RATTR row, entity row

**Authorization attribute**:
A fact about a resource that a Cedar policy may test: one of the fixed platform core (tenant,
status, owner, owner team, connector, collections, sensitivity) or a schema field flagged `authz`.
_Avoid_: ABAC attribute, access dimension, access envelope, tag (when the general concept is meant)

**authz flag**:
Schema's fifth field flag, beside `freeText`, `exact`, `facet` and `sort`, marking a field as an
authorization attribute.
_Avoid_: auth field, secured field, permission field

**Policy template**:
A Permissions-owned Cedar template that a tenant admin instantiates with a principal, field, value
and actions to create an attribute rule over the tenant's own fields without a deploy.
_Avoid_: custom policy, rule, dynamic policy

**Grant filter**:
The query filter Search compiles from the principal's resolved grants over the authorization
attributes in the asset document, so a list shows only what the edge would permit.
_Avoid_: visibility filter, readable_by, access filter, post-filter

## Seeding

**Seed**:
A platform-default resource created at deploy time through an owner's API route by the seeding
stack.
_Avoid_: fixture, bootstrap data, custom resource (for the data itself)

**Seed-managed**:
The state of a seedable resource that the seeding stack still updates. A user edit ends it and the
resource becomes user-managed.
_Avoid_: seed-owned, system-owned, locked

**Protected (resource)**:
A resource whose owner enforces an invariant on it regardless of who manages it, such as the
`platform-operators` permission set keeping at least one user.
_Avoid_: system, immutable, read-only, seed-managed

## Search and entities

**Index owner**:
The domain that owns an OpenSearch index end to end: mapping, revisions, aliases and document
writes. Assets owns the asset and segment indexes; Entities owns the entity index; Search owns no
projection index, only its own search-telemetry index.
_Avoid_: projection owner (when Search is meant), indexer

**Primary asset**:
The one asset an entity pins as its representative, shown large on the entity page and as card art,
with an optional timecode. Everything else about that asset is fetched from Assets.
_Avoid_: hero asset, key asset, thumbnail asset
