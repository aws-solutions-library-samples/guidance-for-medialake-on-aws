# Connecting pipelines together

**You want to:** make one pipeline lead to another — because one produces what the
other needs, because one must run after another, or because one is a reusable part
of another.

> **Two passes to import the pack.** Two of the learning pipelines need the id of a
> pipeline the import itself creates, and a required variable has to be answered when
> the import is *submitted* — a job parked on a missing one cannot be resumed with it.
> So: import **Pipeline Basics — Learning Pack**, which brings *First Pipeline*,
> *Chain by Artifact* and *Sub-workflow Child*; then open the one whose id you need,
> copy it from the URL, and import *Chain by Event* or *Sub-workflow Parent* on its own
> with that id (Templates → the entry → **Import**, and fill the variable).

There are three mechanisms. They are not interchangeable; the table says which to
pick.

| Mechanism | Trigger / node | Coupling | The downstream pipeline knows… | Waits? | Learning pack |
|---|---|---|---|---|---|
| **By artifact** | `representation-registered-trigger` | loosest | that a representation of a purpose exists | no | *Learn: Chain by Artifact* |
| **By event** | `pipeline-event-trigger` | by id | which pipeline finished (and optionally its output) | no | *Learn: Chain by Event* |
| **As parent and child** | `invoke-pipeline` | tightest | it was invoked, with what input | **yes** — the parent waits for the result | *Learn: Sub-workflow Parent* + *Child* |

## 1. By artifact

*Learn: First Pipeline* ends by registering a `proxy/web` representation. *Learn:
Chain by Artifact* starts with a `representation-registered-trigger` filtered to
`proxy/web`. Neither names the other.

**Try it.** Both are already imported and deployed from chapter 2? Then run *Learn:
First Pipeline* on an image and open **Executions**. Within a few seconds a second
execution appears: *Learn: Chain by Artifact*, started by the registration. Open its
`echo` step: the payload is the registration event — asset id, representation id,
purpose.

**When to use it.** When the *thing* matters and the *producer* does not. Anything
that should happen to every new transcript, every new thumbnail, every new proxy —
however it was made, including by pipelines that do not exist yet.

**Watch for:** it fires on *every* matching registration. On a deployment where
several pipelines produce `proxy/web`, that is every one of them.

## 2. By event

*Learn: Chain by Event* starts with a `pipeline-event-trigger` on
`ExecutionCompleted` from one specific pipeline. That pipeline is identified by
**id**, and the id is a required template variable — which is why this pipeline was
*parked* when you imported the pack in chapter 2.

**Finish the import.** Open *Learn: First Pipeline* on the canvas. Its id is the last
segment of the URL (`/workflows/canvas/<id>`). Copy it. Go to **Workflows →
Templates → Imports**, open the learning-pack job, and supply `source_pipeline_id`
for the parked resource. It creates. Deploy it.

**Try it.** Run *Learn: First Pipeline* again. When it completes, *Learn: Chain by
Event* starts. Its `echo` step shows the completion event; because `include_output`
is on, the source run's output rides along.

**When to use it.** Ordering: "after nightly ingest, rebuild the report". Or
alerting: change `event_type` to `ExecutionFailed` and the pipeline only runs when
the other one breaks.

**Watch for:** ids are copied at import. Delete and re-import the source pipeline
and it gets a new id; the trigger goes quiet until you edit it on the canvas.

## 3. As parent and child

*Learn: Sub-workflow Parent* has an `invoke-pipeline` node that starts *Learn:
Sub-workflow Child* as a **child execution**, passes it an input (`input_mapping` —
here, the asset id), and **waits** for the child to finish before its own next node
runs.

**Finish the import.** Open *Learn: Sub-workflow Child*, copy its id from the URL, then
import *Learn: Sub-workflow Parent* on its own and give `child_pipeline_id` that id.
Both deploy on import.

**Try it.** Run the parent on an image. In **Executions**, the parent shows a step
waiting at `Invoke the child and wait`; a second execution appears for the child;
when the child completes, the parent continues and its `echo` step shows the child's
result. Open the parent execution's lineage: the child is linked as its child.

**Failure propagation.** A child that fails fails its parent at the invoke step, with
the child's error attached — the parent is waiting on the child's result, so there is
nothing to carry on with. You can see the same wiring from the other end: abort the
parent while the child is running and the child is aborted with it
(`propagate_abort`).

**When to use it.** When a piece of work is a *step* in something larger and should
be reusable and independently versioned. The parent gets a result back and fails if
the child fails — which is what makes composition safe.

**Watch for:** the child must be `deployed` before the parent runs. `propagate_abort`
is on by default; turn it off for a child whose work must finish once started.

### One child per item (invoke-pipeline 1.2.0)

**Children** on the node chooses how many children a step starts:

| Children | What happens | The step's output |
|---|---|---|
| **One child, wait for it** (default) | As above. | The child's result. |
| **One per item, don't wait** | One child per item in **Items** (or **Items URI**), then the parent goes on at once. Nothing comes back. | `children` (each child's id), `count`. |
| **One per item, wait for all** | One child per item; the parent continues when every child has finished. | `children` with each child's `status` and `output_uri` (or `error`), `count`, `succeeded`, `failed`. |

Each child gets its item in its input under **Item Field** (default `item`). An item
with an `assetId` also makes that asset the child's subject, so a list of assets fans
out to one child run per asset. **Max Items** (default 100, at most 500) refuses a
longer list. With **One per item, wait for all**, **If a Child Fails** either fails the
parent at the first failed child, or waits for all of them and lists the failures, so a
later step (a Conditional Branch on `failed`) decides what to do.

**Or put it inside Map Items.** Choose Invoke Pipeline as a Map Items step and each item
of the Map runs its own child and waits for it, with the Map's own chunking, concurrency
and failure policy. In the child's **Input Mapping**, `items.0` is the item (a chunk of
size 1). Use this for lists longer than 500, or when you want to cap how many children
run at once.

Which fan-out to use:

- **Publish Event per Item** announces items; any number of pipelines subscribed to the
  event start, and nobody waits. Best when the consumers are separate concerns.
- **Invoke Pipeline, one per item** starts one named pipeline per item; wait for all of
  them, or not.
- **Map Items** runs one step per item *inside* this run and waits for all; with Invoke
  Pipeline as that step, each item is a child pipeline.

## Choosing

- If you find yourself copying a pipeline's id into another pipeline for the third time, you probably want **by artifact** — let the data connect them.
- If the second pipeline needs the first one's *result*, not just to know it finished, you want a **child** — the result comes back.
- If you need to run *after* something but do not need anything from it, **by event** is the least machinery.

## When it goes wrong

- **The downstream pipeline never starts (by artifact).** Check the trigger's purpose filter matches what the upstream registers — `proxy/web`, not `proxy/viewing`. Check it is `deployed`.
- **Never starts (by event).** The id in the trigger is stale, or the event type is wrong (`ExecutionCompleted` does not fire for a failed run — that is `ExecutionFailed`).
- **The parent fails at the invoke step with "not found".** The child is not deployed, or `child_pipeline_id` points at a deleted pipeline.
- **The parent waits forever.** The child is stuck; open the child's execution. Aborting the parent aborts the child when `propagate_abort` is on.
- **One per item: "more than max_items".** Raise **Max Items** (up to 500), or put Invoke Pipeline inside a Map Items node.
- **One per item, wait for all: the parent fails at the invoke step.** A child failed and **If a Child Fails** is *Fail the step*; the error names the child's index and execution id.

Next: [Deploying](08-deploying.md).
