/**
 * Pipelines table — data-grid column definitions.
 *
 * Extracted from `PipelineList`'s hand-rolled `<table>`, which carried a
 * standing note that it "inherits no sorting or density behaviour". Moving to
 * the shared grid earns those, plus the column manager and per-user persisted
 * chrome, and replaces per-`<td>` Tailwind alignment with column-level
 * `meta.align`.
 *
 * SERVER MODE. Sorting is translated to `sort_by`/`sort_order` and executed by
 * OpenSearch, so a column only offers a sort if it declares `meta.sortField` —
 * see {@link PIPELINE_SORT_FIELDS}. The endpoint allowlists four fields and
 * silently CLAMPS anything else to `updated_at` rather than erroring, so a column
 * that advertised a sort the backend ignores would show an active sort indicator
 * over data ordered by something entirely different.
 */

import { Badge } from '@/shared/components/ui/primitives';
import { ActorLabel } from '@/shared/components/ui/ActorLabel';

import { Satellite, Users } from 'lucide-react';
import { renderDateCell } from '@/shared/components/ui/data-grid';
import type { DataGridColumnDef } from '@/shared/components/ui/data-grid';
import type { UpdateAvailabilityItem } from '@/features/templates/api/updateAvailability';
import { updateAvailabilityKeyOf } from '@/features/templates/api/updateAvailability';
import {
  TemplateVersionCell,
  UpdateAvailableChip,
} from '@/features/templates/components/TemplateUpdateAvailabilityChip';
import type { UpdateAvailability } from '@/shared/api/updateAvailability';
import { shouldShowNodeUpdates } from '@/shared/api/updateAvailabilityGate';
import { nodeUpdateKeyOf } from '@/features/workflow-canvas/api/nodeUpdateAvailability';
import { pipelineNodeVersionPairs } from '../model/nodeVersionRefs';
import { NodeUpdatesChip } from './NodeUpdatesChip';
import { PipelineStatusBadge } from './PipelineStatusBadge';
import { EnvironmentChipRow } from './EnvironmentChip';
import type { Pipeline, EnvironmentAlias } from '../types';
import { PIPELINE_SORT_FIELDS, TRIGGER_TYPE_LABEL_KEYS } from './pipelineListConfig';

type TFn = (key: string, options?: Record<string, unknown>) => string;

export interface PipelineColumnOptions {
  t: TFn;
  /** One bulk currency answer for the page, keyed by runtime ref. */
  currencyByRef?: Record<string, UpdateAvailabilityItem>;
  /**
   * One bulk node update-availability answer for the page, keyed
   * `{nodeId}@{version}`. Combined with the template answer through the shared
   * Q4 gate to decide whether a pipeline shows a "N node updates" chip.
   */
  nodeUpdatesByRef?: Record<string, UpdateAvailability>;
  /** Friendly user labels; falls back to the raw id when directory access is unavailable. */
  resolveUser: (id: string | null | undefined) => string;
  /** Owning-team label; falls back to the raw id. */
  resolveTeam: (id: string | null | undefined) => string;
  /** Pressing a tag badge filters the list by that tag. */
  onTagPress: (tag: string) => void;
  /** Affordance-only: hide the promote entry point when not permitted. */
  canPromote: boolean;
  onPromote: (target: { pipeline: Pipeline; alias: EnvironmentAlias }) => void;
  /** Rendered into the trailing actions column (kept permission-gated by the caller). */
  renderActions: (pipeline: Pipeline) => React.ReactNode;
}

/**
 * Display label for a trigger node type.
 *
 * Unknown types fall back to a humanized form of the id itself — a node type
 * added after this shipped reads as "File Drop" rather than vanishing, at the cost
 * of not being translated. Better a visible untranslated trigger than a silent
 * gap in what fires a pipeline.
 */
function triggerTypeLabel(t: TFn, nodeType: string): string {
  const key = TRIGGER_TYPE_LABEL_KEYS[nodeType];
  if (key) return t(key);
  return nodeType
    .replace(/-trigger$/, '')
    .split('-')
    .filter(Boolean)
    .map((word) => word.charAt(0).toUpperCase() + word.slice(1))
    .join(' ');
}

/**
 * A user/principal id, truncated — these are opaque and can be long.
 *
 * A render function rather than a component on purpose: this module exports
 * column builders and constants, and defining a component here would make
 * react-refresh treat the whole file as a component module and warn about every
 * non-component export.
 */
function renderPrincipal(
  value: string | null | undefined,
  resolveUser: (id: string | null | undefined) => string
) {
  if (!value) return <span className="text-text-secondary">—</span>;
  return (
    <ActorLabel
      actorId={value}
      resolvedLabel={resolveUser(value)}
      className="block min-w-0 whitespace-normal break-words text-text-secondary"
    />
  );
}

export function buildPipelineColumns({
  t,
  currencyByRef,
  nodeUpdatesByRef,
  resolveUser,
  resolveTeam,
  onTagPress,
  canPromote,
  onPromote,
  renderActions,
}: PipelineColumnOptions): DataGridColumnDef<Pipeline>[] {
  const currencyFor = (pipeline: Pipeline) =>
    currencyByRef?.[
      updateAvailabilityKeyOf({ destination: 'pipelines', runtimeResourceId: pipeline.pipelineId })
    ];

  /**
   * How many of a pipeline's system nodes have an update available or are
   * deprecated — gated by the Q4 rule so a template-current pipeline shows none
   * (its nodes move with a new template, not per-node).
   */
  const nodeUpdateCountFor = (pipeline: Pipeline): number => {
    const templateState = currencyFor(pipeline)?.status;
    if (!shouldShowNodeUpdates(pipeline.sourceTemplateId, templateState)) return 0;
    if (!nodeUpdatesByRef) return 0;
    // Sourced through the shared helper so this count and the bulk request the
    // list issues are derived from exactly the same pairs. Reading
    // `configuration.nodes` directly was the defect: the list payload omits
    // `configuration`, so the count was always 0 and the chip never appeared.
    let count = 0;
    for (const pair of pipelineNodeVersionPairs(pipeline)) {
      const answer =
        nodeUpdatesByRef[nodeUpdateKeyOf({ nodeId: pair.nodeId, version: pair.version })];
      if (answer?.state === 'update_available' || answer?.deprecated) count += 1;
    }
    return count;
  };

  return [
    {
      id: 'name',
      accessorKey: 'name',
      header: t('PIPELINES.TABLE.NAME'),
      // Left-aligned (the default): this is the row's identity and the cell is
      // multi-line — description, tags, scope badges, environment chips — so
      // centering it would ragged-edge the whole column.
      // The ONLY flexible track. Every other column is a fixed width, so name
      // absorbs whatever is left instead of taking an equal 1/8 share — the grid
      // defaults an unsized column to `minmax(0, 1fr)`, which is what left a slab of
      // empty space between Status and Active while the names truncated.
      enableHiding: false,
      meta: {
        sortField: PIPELINE_SORT_FIELDS.name,
        width: 'minmax(10rem, 1fr)',
      },
      cell: ({ row }) => {
        const pipeline = row.original;
        return (
          <div>
            <p className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 font-medium text-text">
              {pipeline.name?.trim() || t('PIPELINES.UNTITLED')}
              {/* Update-available nudge: beside the name,
                  only when the server said so. */}
              <UpdateAvailableChip surface="row" item={currencyFor(pipeline)} />
              {/* Node-version updates (update-availability standardization): a
                  count chip, gated so template-current pipelines show none. */}
              <NodeUpdatesChip count={nodeUpdateCountFor(pipeline)} />
            </p>
            {pipeline.description && (
              <p
                className="text-xs text-text-secondary mt-0.5 line-clamp-1"
                data-testid="pipeline-description"
              >
                {pipeline.description}
              </p>
            )}
            {pipeline.tags && pipeline.tags.length > 0 && (
              <div className="flex flex-wrap items-center gap-1 mt-1.5">
                {pipeline.tags.map((pipelineTag) => (
                  <button
                    key={pipelineTag}
                    type="button"
                    onClick={(e) => {
                      // The grid row is activatable; a tag press must filter,
                      // not also trigger the row.
                      e.stopPropagation();
                      onTagPress(pipelineTag);
                    }}
                    aria-label={t('PIPELINES.TAGS.FILTER_BY', { tag: pipelineTag })}
                  >
                    <Badge variant="default">{pipelineTag}</Badge>
                  </button>
                ))}
              </div>
            )}
            {/* Team scope: badge only for team-scoped rows;
                tenant-scoped rows stay clean. Shows the owning team's name when
                the team is resolvable, else the raw teamId. */}
            {pipeline.teamId && (
              <div className="flex flex-wrap items-center gap-1 mt-1.5">
                <Badge variant="primary">
                  <Users className="w-3 h-3 mr-1" />
                  {t('PIPELINES.SCOPE.TEAM_BADGE', {
                    team: resolveTeam(pipeline.teamId),
                  })}
                </Badge>
              </div>
            )}
            {pipeline.satelliteId && pipeline.executionRegion && (
              <div className="flex flex-wrap items-center gap-1.5 mt-1.5">
                <Badge variant="primary">
                  <Satellite className="w-3 h-3 mr-1" />
                  {t('PIPELINES.SATELLITE.MODE')}
                </Badge>
                <Badge variant="default">
                  {t('PIPELINES.SATELLITE.EXECUTION_REGION', {
                    region: pipeline.executionRegion,
                  })}
                </Badge>
              </div>
            )}
            {/* Environment truth: env→version chips per row.
                Pressing a chip opens the guarded promote flow. */}
            {pipeline.environmentAliases && pipeline.environmentAliases.length > 0 && (
              <div className="mt-1.5">
                <EnvironmentChipRow
                  aliases={pipeline.environmentAliases}
                  onChipPress={canPromote ? (alias) => onPromote({ pipeline, alias }) : undefined}
                />
              </div>
            )}
          </div>
        );
      },
    },
    {
      id: 'status',
      accessorKey: 'status',
      header: t('PIPELINES.TABLE.STATUS'),
      meta: { align: 'center', sortField: PIPELINE_SORT_FIELDS.status, width: 128 },
      cell: ({ row }) => <PipelineStatusBadge status={row.original.status} />,
    },
    {
      id: 'active',
      accessorFn: (pipeline) => pipeline.active,
      header: t('PIPELINES.TABLE.ACTIVE'),
      meta: { align: 'center', sortField: PIPELINE_SORT_FIELDS.active, width: 136 },
      cell: ({ row }) => {
        const pipeline = row.original;
        return (
          <div className="flex flex-col items-center gap-1">
            <span className="text-text-secondary">
              {pipeline.active ? t('PIPELINES.TABLE.ACTIVE_YES') : t('PIPELINES.TABLE.ACTIVE_NO')}
            </span>
            {typeof pipeline.bufferedEventCount === 'number' && pipeline.bufferedEventCount > 0 && (
              <Badge variant="warning" className="whitespace-nowrap">
                {t('PIPELINES.TABLE.BUFFERED', { count: pipeline.bufferedEventCount })}
              </Badge>
            )}
          </div>
        );
      },
    },
    {
      id: 'createdAt',
      accessorKey: 'createdAt',
      header: t('PIPELINES.TABLE.CREATED'),
      meta: { align: 'center', sortField: PIPELINE_SORT_FIELDS.createdAt, width: 132 },
      cell: ({ row }) => renderDateCell(row.original.createdAt),
    },
    {
      id: 'updatedAt',
      accessorKey: 'updatedAt',
      header: t('PIPELINES.TABLE.UPDATED'),
      // The default sort, and the endpoint's own default — so it ships visible.
      // A hidden column carrying the active sort leaves the user no indicator of
      // what the list is ordered by.
      meta: { align: 'center', sortField: PIPELINE_SORT_FIELDS.updatedAt, width: 132 },
      cell: ({ row }) => renderDateCell(row.original.updatedAt),
    },
    {
      id: 'triggerTypes',
      // An accessor is REQUIRED for the sort affordance to appear, even though the
      // ordering happens server-side: TanStack's `getCanSort()` also checks that the
      // column HAS an accessor, so a display column with only a `cell` silently
      // refuses to sort no matter what `enableSorting` says.
      accessorFn: (pipeline) => (pipeline.triggerTypes ?? []).join(', '),
      header: t('PIPELINES.TABLE.TRIGGERS'),
      // Sortable even though it holds an ARRAY: the backend pins `mode: min`, so
      // this orders by each pipeline's alphabetically-first trigger kind and the two
      // directions are exact reverses. Groups the list by what fires it.
      meta: { align: 'center', sortField: PIPELINE_SORT_FIELDS.triggerTypes, width: 172 },
      cell: ({ row }) => {
        const types = row.original.triggerTypes ?? [];
        if (types.length === 0) {
          // Also what a pipeline indexed before `trigger_types` existed looks
          // like, so this em dash means "none known", not a definite "none".
          return <span className="text-text-secondary">—</span>;
        }
        return (
          <div className="flex flex-wrap items-center justify-center gap-1">
            {types.map((type) => (
              <Badge key={type} variant="default">
                {triggerTypeLabel(t, type)}
              </Badge>
            ))}
          </div>
        );
      },
    },
    {
      id: 'triggerCount',
      accessorKey: 'triggerCount',
      header: t('PIPELINES.TABLE.TRIGGER_COUNT'),
      meta: { align: 'center', width: 116 },
      cell: ({ row }) => (
        <span className="text-text-secondary">{row.original.triggerCount ?? '—'}</span>
      ),
    },
    {
      id: 'nodeCount',
      accessorKey: 'nodeCount',
      header: t('PIPELINES.TABLE.NODES'),
      meta: { align: 'center', width: 96 },
      cell: ({ row }) => (
        <span className="text-text-secondary">{row.original.nodeCount ?? '—'}</span>
      ),
    },
    {
      id: 'currentVersion',
      accessorKey: 'currentVersion',
      header: t('PIPELINES.TABLE.VERSION'),
      meta: { align: 'center', width: 104 },
      cell: ({ row }) => (
        <span className="text-text-secondary">{row.original.currentVersion ?? '—'}</span>
      ),
    },
    {
      id: 'createdBy',
      accessorKey: 'createdBy',
      header: t('PIPELINES.TABLE.CREATED_BY'),
      meta: { align: 'center', width: 160 },
      cell: ({ row }) => renderPrincipal(row.original.createdBy, resolveUser),
    },
    {
      id: 'ownerId',
      accessorKey: 'ownerId',
      header: t('PIPELINES.TABLE.OWNER'),
      meta: { align: 'center', width: 160 },
      cell: ({ row }) => renderPrincipal(row.original.ownerId, resolveUser),
    },
    {
      id: 'sourceTemplateId',
      accessorKey: 'sourceTemplateId',
      header: t('PIPELINES.TABLE.SOURCE_TEMPLATE'),
      // The closest thing to a "system vs hand-built" signal: seeded pipelines
      // carry a template id, canvas-authored ones do not. There is no such flag on
      // the record itself.
      meta: { align: 'center', width: 184 },
      cell: ({ row }) => (
        <span
          className="block whitespace-normal break-words text-text-secondary"
          title={row.original.sourceTemplateId ?? undefined}
        >
          {row.original.sourceTemplateId || '—'}
        </span>
      ),
    },
    {
      id: 'templateVersion',
      header: t('PIPELINES.TABLE.TEMPLATE_VERSION'),
      // Derived from the bulk currency answer rather than the row, so there is
      // no row value to order by — offering a sort here would sort nothing.
      enableSorting: false,
      meta: { align: 'center', width: 184 },
      cell: ({ row }) => (
        <span data-testid="pipeline-template-version">
          <TemplateVersionCell item={currencyFor(row.original)} />
        </span>
      ),
    },
    {
      id: '__actions',
      header: t('common:LABELS.ACTIONS'),
      enableSorting: false,
      enableHiding: false,
      // Header centered with the other columns; the buttons stay right-aligned
      // at the row's edge, where they already were. The cell's own flex
      // `justify-end` overrides the column's inherited text-align, which is why
      // this column renders its own cell instead of using the grid's
      // `rowActions` (that path replaces the cell and would centre the buttons).
      // Three icon buttons at 32px plus gaps.
      meta: {
        align: 'center',
        ariaLabel: t('common:LABELS.ACTIONS'),
        width: 128,
      },
      cell: ({ row }) => (
        <div className="flex items-center justify-end gap-1">{renderActions(row.original)}</div>
      ),
    },
  ];
}
