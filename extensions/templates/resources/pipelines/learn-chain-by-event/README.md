# Learn: Chain by Event

Two pipelines connected by *lifecycle*: this one starts when a specific other pipeline
completes.

## What it does

1. **When the source pipeline completes** (`pipeline-event-trigger`) — listens for `ExecutionCompleted` from one pipeline, identified by id. With `include_output` on, the event carries the source run's output.
2. **Echo** (`echo-rs`) — shows you the completion event.

## When to use

When the ordering matters and the artifact does not: "after nightly ingest finishes,
rebuild the report". Change `event_type` to `ExecutionFailed` and you have a pipeline
that runs only when another one breaks.

## Importing it

`source_pipeline_id` is a **required variable with no default**. The import will pause
and ask you for it. Open the pipeline you want to listen to in the canvas; its id is
the last segment of the URL. Paste it, and the import continues.

That pause is deliberate: a pipeline id belongs to *your* deployment, so no template
can ship a sensible default for it.

## Gotchas

- The id is copied at import. If you delete and re-import the source pipeline, it gets a new id and this trigger goes quiet. Edit the trigger's settings on the canvas to point at the new one.
