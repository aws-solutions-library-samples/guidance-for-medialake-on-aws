/**
 * Review table — data-grid column definitions.
 *
 * Renders API-backed reviews (camelCase projection). No client-side sorting on
 * data columns — the API owns the order — so `enableSorting` is off; the
 * grid preserves server order. Per-segment decision chips render from
 * `segmentStates`.
 */

import { Bot, Cog, User as UserIcon, Workflow } from 'lucide-react';
import { Badge, Tooltip } from '@/shared/components/ui/primitives';
import { formatTimestampFull } from '@/shared/utils';
import type { DataGridColumnDef } from '@/shared/components/ui/data-grid';
import type { Review, SubjectDecision } from '../types/review';
import { subjectStatesOf } from '../utils/subjects';
import {
  creatorTypeShortKey,
  formatDateTime,
  formatRelativeTime,
  priorityBadgeVariant,
  priorityKey,
  segmentDecisionBadgeVariant,
  segmentDecisionKey,
  statusBadgeVariant,
  statusKey,
} from '../utils/review-formatters';

type TFn = (key: string, options?: Record<string, unknown>) => string;

/**
 * A review row with display labels resolved INTO the data (names first, UID
 * fallback — UX rule). Labels live on the row, not in cell closures, so the
 * grid re-renders them when the user/team lookups settle after first paint.
 */
export interface ReviewRow extends Review {
  /** Resolved assignee names (or team name for team assignments). */
  assigneesLabel: string;
}

// A plain icon picker (not a component) so this stays a column-builder module.
function creatorIcon(type: string, size = 14) {
  if (type === 'workflow') return <Workflow size={size} />;
  if (type === 'agent') return <Bot size={size} />;
  if (type === 'system') return <Cog size={size} />;
  return <UserIcon size={size} />;
}

/** Ordered segment decision entries for a review's chip row. */
function segmentEntries(review: Review): Array<{ id: string; decision: SubjectDecision }> {
  // List projections carry no subjects, only counts; detail reads carry both.
  const states = subjectStatesOf(review);
  return Object.entries(states).map(([id, state]) => ({ id, decision: state.decision }));
}

export function buildReviewColumns(t: TFn, locale = 'en'): DataGridColumnDef<ReviewRow>[] {
  return [
    {
      id: 'content',
      accessorFn: (r) => r.title,
      header: t('TABLE.CONTENT_DETAILS'),
      enableSorting: false,
      cell: ({ row }) => {
        const r = row.original;
        const creatorLabel = t('TABLE.CREATED_BY', {
          type: t(creatorTypeShortKey(r.createdByType)),
        });
        const segments = segmentEntries(r);
        return (
          <div className="max-w-[360px]">
            <div className="flex items-center gap-2">
              <Tooltip content={creatorLabel}>
                {/* role="img": aria-label is not allowed on a plain span (WCAG 4.1.2). */}
                <span className="text-text-secondary" role="img" aria-label={creatorLabel}>
                  {creatorIcon(r.createdByType)}
                </span>
              </Tooltip>
              <span className="font-medium text-text truncate">{r.title}</span>
              {r.isOverdue && (
                <Badge variant="danger" aria-label={t('TABLE.OVERDUE')}>
                  {t('TABLE.OVERDUE')}
                </Badge>
              )}
              {r.needsStaffing && (
                <Badge variant="warning" aria-label={t('TABLE.NEEDS_STAFFING')}>
                  {t('TABLE.NEEDS_STAFFING')}
                </Badge>
              )}
            </div>
            {r.instructions && (
              <p className="mt-1 text-xs text-text-secondary line-clamp-1">{r.instructions}</p>
            )}
            {/* Per-segment decision chips — one chip per segment. */}
            {segments.length > 0 && (
              <div className="mt-1.5 flex flex-wrap gap-1" aria-label={t('TABLE.SEGMENT_CHIPS')}>
                {segments.map(({ id, decision }) => (
                  <Badge key={id} variant={segmentDecisionBadgeVariant(decision)}>
                    {t(segmentDecisionKey(decision))}
                  </Badge>
                ))}
              </div>
            )}
          </div>
        );
      },
    },
    {
      id: 'status',
      accessorKey: 'status',
      header: t('TABLE.STATUS'),
      enableSorting: false,
      cell: ({ row }) => (
        <Badge variant={statusBadgeVariant(row.original.status)}>
          {t(statusKey(row.original.status))}
        </Badge>
      ),
    },
    {
      id: 'priority',
      accessorKey: 'priority',
      header: t('TABLE.PRIORITY'),
      enableSorting: false,
      cell: ({ row }) => (
        <Badge variant={priorityBadgeVariant(row.original.priority)}>
          {t(priorityKey(row.original.priority))}
        </Badge>
      ),
    },
    {
      id: 'assignees',
      accessorKey: 'assigneesLabel',
      header: t('TABLE.ASSIGNEES'),
      enableSorting: false,
      cell: ({ row }) => (
        // Names first (UX rule) — resolved into the row data by ReviewTable.
        <span className="block truncate text-text">{row.original.assigneesLabel || '—'}</span>
      ),
    },
    {
      id: 'dueDate',
      accessorKey: 'dueAt',
      header: t('TABLE.DUE_DATE'),
      enableSorting: false,
      cell: ({ row }) => {
        const dueAt = row.original.dueAt;
        if (!dueAt) return <span className="text-text-secondary">—</span>;
        // The tooltip carries seconds and the viewer's timezone. It matters more
        // here than anywhere else: the visible text is RELATIVE ("in 3 hours"), so
        // this is the only place the actual moment appears at all.
        return (
          <Tooltip content={formatTimestampFull(dueAt)}>
            <span className="text-text-secondary whitespace-nowrap">
              {formatRelativeTime(dueAt, locale) || formatDateTime(dueAt, locale)}
            </span>
          </Tooltip>
        );
      },
    },
    {
      id: '__actions',
      header: t('TABLE.ACTIONS'),
      enableSorting: false,
      meta: { align: 'right', ariaLabel: t('TABLE.ACTIONS') },
    },
  ];
}
