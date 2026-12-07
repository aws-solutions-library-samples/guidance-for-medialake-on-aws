# Deploying

**You want to:** make a pipeline live, understand what that does, know what can
fail, and know what changes afterwards without you.

## What Deploy does

**Deploy** (canvas, top right) turns the saved graph into running infrastructure.
The confirmation dialog summarises what will be created; the progress panel then
walks through the stages from chapter 1:

1. **validating** — the graph is re-checked against the catalog, exactly as on save. Anything wrong stops here, with a code.
2. **provisioning** / **creating resources** / **processing nodes** — each node's runtime is provisioned at its pinned version.
3. **building** / **creating state machine** — the graph becomes a state machine.
4. **creating event rules** — the trigger is armed.
5. **finalizing** → `deployed`.

The first deploy of a new pipeline takes a minute or two. Redeploys are faster: only
what changed is touched.

## Pinning

At deploy, every node is pinned to a concrete version, chosen from its version
range against *this* deployment's catalog. Shipped templates use patch-only ranges
(`~1.2.0` = "1.2.x"); a node you placed by hand gets the same, around the version it
had. The pin is written into the pipeline and shown on the node badge.

Two consequences:

- Two instances of one node type in a pipeline always resolve to the **same** version. If you somehow have two different versions pinned (an old template did this), deploy refuses with `PIPE_MIXED_NODE_VERSIONS`. Use the update badge to align them.
- A deployed pipeline is **reproducible within its patch band**: the same nodes at the same versions every run — except for the automatic patch adoption below.

## Redeploy

Editing a deployed pipeline and saving does not change what runs. The canvas shows
the *redeploy needed* banner with a **Redeploy** button. Redeploy takes a lock on the
pipeline (so two people cannot redeploy at once — the second sees a conflict and
retries), rotates the version, and runs the stages again. Executions already in flight
finish on the definition they started with; new ones use the new one.

**Pause** (Pipelines list) disarms the trigger without undeploying. Resume re-arms it.

## What moves on its own: automatic patch adoption

When the catalog publishes a **patch** release of a node — `1.2.0 → 1.2.1`, a fix —
every deployed pipeline using that node within its range **adopts it automatically
and redeploys**. You do not click anything. The pipeline's version history gains an
entry labelled *Adopted node patch* naming the node, the old and new version, so you
can always see when and why a redeploy happened.

Minors and majors never move a pipeline on their own. They appear as an available
update (chapter 3); you choose.

**Turning it off.** Per pipeline: the *Automatically adopt node patches* switch in the
pipeline's settings. Off, patches appear as available updates like minors do. There
is no global switch; the default is on, because a fix shipped is a fix you want.

**If an adoption's redeploy fails**, the pipeline's pin is put back and the failure
shows as an available update with the reason. Nothing is retried for that node
version; you decide.

## When it goes wrong

Errors a person can cause, and what to do:

| Code / message | Meaning | Fix |
|---|---|---|
| `PIPE_003` | another pipeline in your account has this name | rename |
| `PIPE_004` | the name has characters the platform does not accept (letters, digits, `-`, `_`; no spaces) | rename |
| `PIPE_009` | a required input has no incoming edge | connect it |
| `PIPE_011` | an edge names an output handle the node (at this version) does not have | reconnect using the handle name in the reference page |
| `PIPE_014` | a node type is not in this deployment's catalog | replace the node |
| `PIPE_036` | a node is pinned to a retired version, one that calls something the platform no longer has; the message names the replacement | move the node to the version it names (the update badge, or Update to in the step's Docs › Change Log), then save |
| `PIPE_MIXED_NODE_VERSIONS` | two instances of one node type at different versions | align them with the update badge |
| `PIPE_NODE_RANGE_UNRESOLVABLE` | no version in the catalog satisfies a node's range; the message lists what is available | choose an available version with Update to in the step's Docs › Change Log |
| `PIPE_NODE_RANGE_MIXED` | two instances of one node type declare different ranges | give them the same version |
| `PIPE_LOCK_CONFLICT` (409) | someone else is deploying this pipeline right now | wait, refresh, retry |

Anything else in the progress panel is an infrastructure error. Copy the pipeline id
and the stage it failed at when you report it. Whatever was deployed before is still
running.

Next: [Running and watching](09-running.md).
