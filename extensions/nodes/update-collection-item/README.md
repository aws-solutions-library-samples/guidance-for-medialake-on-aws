# Update Collection Item

Changes one item (`PATCH /v1/collections/{id}/items/{refKey}`).

- **Move**: put the item after one neighbour, before another, or between the two. Only *After* sends it to the end; only *Before* sends it to the start.
- **Set Range**: give a segment item a new start and end in seconds. The new range keeps the old one's place in the order. The item's reference key changes with its range, so use `ref_key` from the output afterwards.

Item is a reference key (`ASEG#...`), or any item or reference the node can read.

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
