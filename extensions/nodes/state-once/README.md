# State Once

Continues on **First** the first time a run of a state group reaches the step and on
**Duplicate** every later time, so a pipeline does something once per group: one "new
live source" notification per TAMS source, or one expensive enrichment per entity.

- **Needs pipeline state.** The pipeline declares `settings.state` with the `pipeline`
  scope enabled, and a group key (`settings.state.groupKey`, for example
  `{{trigger.params.source_asset_id}}`), or the step sets **Group**.
- **How it decides.** The node writes the pipeline-state document of its `once` slot
  with `expected_revision=0`, which the store applies only when the document does not
  exist. Two runs of one group racing each other produce exactly one First; no lock is
  held. The losing run reads the marker back and reports which execution was first.
- **Window.** The marker lives for the pipeline scope's `ttlDays`; once it expires the
  next run is First again. For a long window (up to 1,095 days) keep the scope's
  `maxDocumentBytes` at 128 KiB or less, which validation requires for long TTLs.
- **Reset.** Deleting the pipeline, or raising `settings.state.epoch`, removes the
  markers.
- **Sharing.** Map the slot to a document name with `state_documents: {"once": "<name>"}`
  to give two State Once steps separate markers (or the same one).
- **Never reused.** Step replay never reuses this step's output: a reused First would
  skip the write.

Outputs: `first` and `duplicate` carry `outcome`, `group`, `first_execution_id`,
`first_at` and `revision`. An unwired output ends the run successfully on that outcome
("continue only on First").
