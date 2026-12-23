# Update Collection

Updates a collection (`PATCH /v1/collections/{id}`).

The API writes only at the version the caller read and replaces `metadata` as a whole. The node reads the collection, applies the change to what it read and writes at that version. If another writer got in between, it reads again and retries, up to three times, so two steps updating one collection do not undo each other.

**Metadata Mode** *Merge* keeps the fields Metadata does not name; *Replace* drops them. **Remove Metadata Keys** deletes top-level fields and is applied last. Set **Expected Version** to refuse the write when the collection has moved on, instead of following it. Fields left empty are not changed.

**Metadata and the collection type.** The Collections service checks metadata against the collection's type. The built-in *default* type declares no metadata fields, so a step that sets Metadata on a default collection fails with `METADATA_VALIDATION_FAILED` ("Type 'default' has no schema block, so it takes no metadata"). Change the name or description, or create the collection with a type that declares the fields.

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
