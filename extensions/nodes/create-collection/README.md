# Create Collection

Creates a collection (`POST /v1/collections`).

The API has no idempotency key, so a retried create makes a second collection. This node therefore does not retry. With **If One Exists** set to *Reuse it*, it first looks for a collection of the same name under the same parent and returns that one. The lookup reads the search index, which can lag a create by a second or more, so it protects a rerun, not two creates in the same moment.

With **Owner** empty, the collection belongs to whoever the step acts as: the person, the run-as team, or, for a pipeline acting as itself, the tenant, shared with everyone as editor so the pipeline's next step can reach it. A pipeline acting as itself cannot create a collection when tenant-wide sharing is turned off.

**Metadata and the collection type.** The Collections service checks metadata against the collection's type. The built-in *default* type declares no metadata fields, so a step that gives Metadata with the default Type fails with `METADATA_VALIDATION_FAILED`. Set **Type** to one that declares the fields.

## Who the step acts as

The step reaches the collections its actor can, decided for every call:

| When | The step acts as | It reaches |
|---|---|---|
| A signed-in person started the run (a manual run, a run from the bin, a Re-run, a test) | That person | What that person can |
| Nobody started it, and the pipeline has a **Run as** user | That user | What that user can |
| Nobody started it, and the pipeline has a **Run as** team | That team, as a member | What the team owns or is shared |
| Otherwise | The pipeline itself | Collections shared with everyone, to read, change and delete |

A collection the actor cannot reach is refused the same way as one that does not exist: the
step fails with "You don't have access to this resource, or it doesn't exist" (HTTP 403 from the
API's authorizer, 404 from the service itself). The
actor's access is read at the time of the call, so access that was removed stops working in
runs already in flight. A person who is a tenant admin does not pass that on: the step
reaches what they own or are shared, not every collection.
