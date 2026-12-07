# Requeue Self

Starts this same pipeline again once per item, from a scheduled run only. A
scheduled sweep can then hand each piece of unfinished work (for example each live
hour whose last window never closed it) to a normal run of the pipeline, with that
item's own state group.

- **Addressing.** The step never takes a pipeline id or name. It starts the pipeline
  it runs in, on that pipeline's trigger queue, whose name the deploy worker gives it
  (`PIPELINE_TRIGGER_QUEUE_NAME`). Redeploy after a rename and the name follows.
- **Items.** `items` is a reference to a list (`{{nodes.classify.output.stale}}`), at
  most `max_items` (500). Each item is an object with an `assetId`, which becomes the
  run's subject, while the whole item becomes its params; a plain asset id string also
  works. An empty list starts nothing and returns `started: 0`.
- **Only from scheduled runs.** Set `runOrigin` to the trigger's origin kind,
  `{{nodes.<trigger alias>.output.origin.kind}}`. The step refuses unless it equals
  `requireOrigin` (`schedule`). The runs it starts are `spawned`, so they can never
  re-queue again. Validation (`PIPE_041`) refuses a pipeline that has no
  `schedule-trigger`, another `requireOrigin`, or a literal `runOrigin`.
- **Duplicates.** A step retry after a partial batch failure re-sends items under new
  execution names. Pair the step with `settings.state.singleFlight`, so a duplicate
  waits for the first run of its group and then finds the work done.

Output `result`: `started` and `execution_names`.
