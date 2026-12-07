# Learn: Sub-workflow Parent

Two pipelines connected as *parent and child*: this one calls another and waits for
its result.

## What it does

1. **Run** (`manual-trigger`).
2. **Invoke the child and wait** (`invoke-pipeline`) — starts *Learn: Sub-workflow Child* as a child execution, passing the asset id through `input_mapping`, and pauses until it finishes. `propagate_abort` means aborting this run aborts the child too.
3. **Echo the child's result** (`echo-rs`).

## When to use

When one pipeline is a step in another. Unlike chaining by event, the parent
*waits*, gets the child's result back, and fails if the child fails. Executions show
the two runs as a parent–child pair with lineage.

## Importing it

Import *Learn: Sub-workflow Child* first, open it in the canvas, and copy its id from
the URL. `child_pipeline_id` is a required variable here — the import pauses until
you supply it.

## Gotchas

- The child must be deployed before the parent runs, or the invoke fails with a not-found.
- Abort propagation is on by default. Turn `propagate_abort` off if the child does work that must finish once started.
