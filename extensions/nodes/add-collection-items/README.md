# Add Collection Items

Adds items by hand (`POST /v1/collections/{id}/items`), 250 to a call.

An entry is an asset id, a platform reference, a collection item, or an object with an asset id and an extent or a start and end in **seconds**. A row with a start and end and no asset id is a part of the run's subject asset, so a lane of shots or scenes can be wired straight in. A segment's range is kept as whole milliseconds.

Adding what is already there is `skipped`, so a retry converges. A bad entry fails alone: `summary.failed` counts them, and **Fail On Item Errors** turns any failure into a failed step. Items go to the end of the collection in the order given.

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
