# Running and watching

**You want to:** start a run, watch it, see what each step produced, follow it across
connected pipelines, and find out why something failed.

## Starting a run

- **From assets.** Add assets to the **asset bin**, open it, select some, pick a pipeline. The picker lists deployed pipelines whose trigger accepts those assets. If the pipeline declares a trigger form, you fill it here. Launching several assets creates a **run group** — one entry that tracks all the runs.
- **From the canvas.** **Test Pipeline** runs the current canvas as a draft, without deploying (chapter 4).
- **From the pipeline's own trigger.** Ingest, schedule, another pipeline — chapter 6. Nothing to do; it starts.

## Executions

**Workflows → Executions** lists every run: pipeline, status, when it started, how
long it took, which assets were involved, and whether it was a test. Filter by
pipeline or status; search error messages.

Open an execution:

- **Timeline** — every step in order with its status and timing. Parallel branches show side by side.
- **Step inspector** — click a step for its inputs, its output, its logs, and any error. This is where you look up what `{{nodes.<alias>.output.…}}` would resolve to: the *output* pane is exactly that object.
- **Calls** — in the step inspector, every call the node made while it ran, whether the node is written in Python or Node.js: model calls through the Models Service, HTTP requests (including to third parties such as TMDB), and AWS calls such as MediaConvert or S3. Each row shows what was called, the status, and how long it took; open a row for the request that was sent and the response that came back. Retries appear as separate rows. Signing headers, the signatures on presigned URLs, and secret values are removed before anything is stored, and very chatty steps keep the first 200 calls and count the rest.
- **Involved assets** — what the run read and what it produced. Produced assets link straight to the asset.
- **Cost** — an estimate of what the run spent, per step, where the platform can measure it.

## Replay

An execution can be **replayed on the canvas**: the graph with each node coloured by
what happened, a playback clock, and the ability to step through. Open it from the
execution's actions. It is the fastest way to understand a run you did not watch.

Choose **Playback** on a finished run to scrub or play its recording. The badge beside the
clock says how complete the recording is: *Playback verified*, *Verifying recording* for up to
ten minutes after a run ends, or *Partial recording* when some events were never recorded;
a partial recording still plays, showing only what was recorded. A run that is still going
shows *Live — recording catching up* until it ends. Play starts at a speed that fits the
run's length (real time for a short run, faster for a long one); change it with the speed
menu. Anyone who can view pipelines can use Playback; Re-drive and Abort need permission to
run them.

## Lineage across pipelines

Connected pipelines (chapter 7) produce connected executions:

- A **child** execution shows its parent, and the parent shows its children. Open either from the other.
- A run started **by event** or **by artifact** shows what started it — the source run, or the representation.
- Following an *asset* through its involved-assets links gets you from the run that produced a representation to the runs that consumed it.

## When a run fails

1. Open the execution. The failed step is marked; its inspector shows the error.
   If the node called something that refused it, its **Calls** tab has the refusal verbatim — the status and the response body — which is usually the real reason behind a generic "failed during execution".
2. If the error is a `VAR_00x` code, it is a reference problem — chapter 5's table.
3. If it is a node error, the message comes from the node itself; the node's reference page usually names the condition under **Gotchas**.
4. If a child failed, the parent's invoke step carries the child's error; open the child from lineage.

**Retry** re-runs a failed execution from the failed step where the pipeline allows
it. **Redrive** (for steps that ended in a dead-letter queue) re-submits just that
step. Both are in the execution's actions and both are recorded in the timeline.

## When it goes wrong

- **A run is stuck `running`.** Some steps legitimately wait (a child pipeline, an external job, a `delay`). Check which step is current; if it is waiting on a child, open the child. If nothing is happening at all, abort it and report the execution id.
- **The picker does not offer my pipeline.** It is not `deployed`, or its trigger does not accept the selected asset types.
- **Test runs pollute the list.** Filter by *not test*. Test runs are ephemeral and are cleaned up.
- **I cannot find a run I know happened.** Executions are archived after a retention period; archived runs are still findable, but slower to open.

You have reached the end of the walkthrough. The [Node reference](10-node-reference/index.md)
is where you go next, every time you add a node.
