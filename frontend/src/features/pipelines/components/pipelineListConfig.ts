/**
 * Grid configuration for the pipelines list — sort mapping, row estimate, and
 * which columns ship hidden.
 *
 * A plain `.ts` sibling rather than constants inside `pipeline-columns.tsx`:
 * react-refresh's `only-export-components` rule classifies an uppercase export
 * with a non-literal initializer as a component, which made every other export in
 * that `.tsx` file (the column builder itself) look like a stray non-component
 * export and warn. Shared by the columns and the list, which is why it is not
 * buried in either.
 */

/**
 * Column id → the backend sort field it maps to.
 *
 * These six are the endpoint's entire sort allowlist (`name`, `status`, `active`,
 * `created_at`, `updated_at`, `trigger_types`). Every other column omits `sortField` and is
 * therefore unsortable in the UI, which is the honest presentation: asking to sort
 * by node count returns HTTP 200 with rows ordered by `updated_at`, so a column
 * that advertised it would show an active sort indicator over data ordered by
 * something else.
 *
 * Shared with the query-params translation in `PipelineList` so the columns and
 * the request can never disagree about what is sortable.
 */
export const PIPELINE_SORT_FIELDS = {
  name: 'name',
  status: 'status',
  active: 'active',
  createdAt: 'created_at',
  updatedAt: 'updated_at',
  // Sorting an ARRAY field orders by each pipeline's alphabetically-first trigger
  // kind (the backend pins `mode: min`, so ascending and descending are exact
  // reverses of each other rather than two different groupings). Reads as "group
  // the list by what fires it", which is the useful question.
  triggerTypes: 'trigger_types',
} as const;

/**
 * The seven trigger node types, mapped to their i18n label keys.
 *
 * The authoritative set is `TRIGGER_NODE_TYPES` in
 * `backend/src/pipelines/domain/trigger_provisioner.py`. Kept here as the single
 * frontend copy so the Triggers column and the Triggers filter cannot drift into
 * disagreeing about what a trigger kind is called.
 *
 * An unknown value (a node type added after this shipped) is NOT an error — the
 * column humanizes it and the filter simply does not offer it.
 */
export const TRIGGER_TYPE_LABEL_KEYS: Record<string, string> = {
  'agent-trigger': 'PIPELINES.TRIGGER_TYPE.AGENT',
  'batch-settled-trigger': 'PIPELINES.TRIGGER_TYPE.BATCH_SETTLED',
  'connector-event-trigger': 'PIPELINES.TRIGGER_TYPE.CONNECTOR_EVENT',
  'connector-ingest-trigger': 'PIPELINES.TRIGGER_TYPE.CONNECTOR_INGEST',
  'manual-trigger': 'PIPELINES.TRIGGER_TYPE.MANUAL',
  'pipeline-event-trigger': 'PIPELINES.TRIGGER_TYPE.PIPELINE_EVENT',
  'schedule-trigger': 'PIPELINES.TRIGGER_TYPE.SCHEDULE',
  'service-event-trigger': 'PIPELINES.TRIGGER_TYPE.SERVICE_EVENT',
  'webhook-trigger': 'PIPELINES.TRIGGER_TYPE.WEBHOOK',
};

/**
 * Row height at dense density, for the virtualizer's initial estimate.
 *
 * 52px, MEASURED in the browser (all rows identical). The name cell governs, not the
 * actions cell: it is deliberately two lines — the pipeline name over its
 * description — which comes to 51px, where the 32px action button inside `--dg-pad-y`
 * 0.375rem reaches only 44px.
 *
 * This was 45 while every column shared an equal `1fr` and names wrapped to two or
 * three lines: rows were taller AND ragged, so no single estimate was right. Giving
 * the other columns fixed widths let the name fit on one line and made the height
 * uniform, which is what makes a measured value meaningful here.
 *
 * A row carrying tag badges, a team/satellite badge or environment chips is still
 * taller. That is the safe direction — the virtualizer measures real rows and
 * corrects — so expect scrollbar drift on a heavily-annotated list, not a bug.
 */
export const PIPELINE_ROW_ESTIMATE = 52;

/**
 * Columns that ship hidden, reachable from the column manager.
 *
 * The list response carries far more than a readable default view can hold, so the
 * fields that answer a specific question (who made this, which template, how big
 * is the graph) are available but out of the way. The default view keeps what the
 * hand-rolled table showed, plus Updated and Triggers.
 *
 * Only honoured for columns the user has never toggled: `useDataGrid` merges this
 * map UNDER the persisted visibility, so an explicit choice always wins.
 */
export const PIPELINE_INITIAL_COLUMN_VISIBILITY = {
  // Created is the weaker of the two timestamps for a list you scan: it answers
  // "when did this appear" where Updated answers "is anyone still touching it",
  // which is also the default sort. Available from the column manager, and its
  // exact moment is on hover either way.
  createdAt: false,
  triggerCount: false,
  nodeCount: false,
  createdBy: false,
  ownerId: false,
  currentVersion: false,
  sourceTemplateId: false,
} as const;
