# Remove Collection Items

Removes items by hand (`POST /v1/collections/{id}/items/remove`), 250 to a call.

An entry is a reference key, an asset id, a reference, or a collection item, as for Add Collection Items. Removing an item a rule feeds marks it *excluded* so the rule does not add it back; it can be restored. Removing what is not a member is `skipped`, so a retry converges. The assets and entities themselves are never changed.

Set **Remove All** to empty the collection: the node lists its items and removes every one, up to Max Items.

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
