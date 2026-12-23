# List Collection Items

Lists a collection's items (`GET /v1/collections/{id}/items`), following the cursor until Max Items is reached.

- `items`: the items in the collection's own order. Each has `kind`, `refKey`, `ref` (the platform reference, with the in and out of a segment) and `orderKey`. This is the list Map Items iterates by default.
- `refs`: the same items as bare references, ready for Add Collection Items.
- `asset_ids`: the distinct assets the items belong to, in order.
- `count`, `truncated`: how many were returned, and whether more were left.

Items a rule feeds and a person removed are *excluded*; they are left out unless **Include Excluded** is on.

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
