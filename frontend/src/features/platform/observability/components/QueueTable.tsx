/**
 * QueueTable — every managed queue, paired with its dead-letter queue, grouped by
 * the service that owns it.
 *
 * **One row per queue, not per SQS resource.** A main queue and its redrive DLQ
 * answer one question together — "is work waiting, and has any failed out?" — so
 * they share a row: the main queue's waiting / in-flight / oldest columns, then a
 * dead-letter column with the DLQ's depth. Listing them as separate rows doubled
 * the table (138 queues → 76 rows on a live deployment) and put the two halves of
 * one answer in different places, depending on the sort. Lambda failure
 * destinations have no source queue; they get their own row with only the
 * dead-letter column filled. A runtime pipeline's three queues (trigger, trigger
 * DLQ, step DLQ) are one row named after the pipeline; its dead-letter count sums
 * both DLQs.
 *
 * A non-empty dead-letter count links to the failed-message inbox filtered to that
 * row's DLQs. "Oldest" is blank on an empty queue — "0s" on every row is noise.
 *
 * **Grouped by service**, because a flat list is a wall: each service renders as a
 * collapsible section headed by its rollup — waiting, failed, worst age — so the
 * collapsed view already answers "which service has a backlog, which has failures"
 * without opening anything. Waiting and failed are counted separately: a deep main
 * queue is load, a non-empty DLQ is lost work, and summing them hid which was which.
 * Sections with either, or with an unreadable depth, start expanded.
 *
 * Depth is live (`GetQueueAttributes`); age comes from CloudWatch and lags by
 * minutes. The deployment prefix `{prefix}-{env}-` is trimmed from names (full name
 * on hover) since it is identical on every row.
 */

import { useMemo, useState, type ReactNode } from 'react';
import { Link } from '@tanstack/react-router';
import { ArrowDown, ArrowUp, ChevronDown, ChevronRight } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Badge, Button, Input, Surface } from '@/shared/components/ui/primitives';
import { formatDuration, formatNumber } from '@/shared/utils/format';
import type { ManagedQueue } from '../types';
import { domainLabel } from '../utils/labels';
import { commonNamePrefix, pairQueues, rowDlqs, type QueuePair } from '../utils/queues';

export interface QueueTableProps {
  queues: ManagedQueue[];
  /**
   * Group rows by owning domain. On by default; the domain detail page passes
   * `false` because its table is already scoped to one domain, where a single
   * group header would only add noise.
   */
  showDomain?: boolean;
}

type Row = QueuePair<ManagedQueue> & { domain: string };

type SortColumn = 'name' | 'depth' | 'inFlight' | 'oldest' | 'failed';
type SortDirection = 'asc' | 'desc';

const VALUE: Record<Exclude<SortColumn, 'name'>, (row: Row) => number | null | undefined> = {
  depth: (row) => row.main?.depth,
  inFlight: (row) => row.main?.inFlight,
  oldest: (row) => row.main?.oldestMessageAgeSeconds,
  failed: (row) => failedOf(row),
};

/**
 * Messages across every DLQ on the row (a pipeline row has two). `undefined` when
 * the row has no DLQ; `null` when any of its DLQ depths could not be read, since
 * a partial sum would understate the failures.
 */
function failedOf(row: Row): number | null | undefined {
  const dlqs = rowDlqs(row);
  if (dlqs.length === 0) return undefined;
  if (dlqs.some((queue) => queue.depth == null)) return null;
  return dlqs.reduce((sum, queue) => sum + (queue.depth ?? 0), 0);
}

/**
 * Nullable numerics sort missing values last in both directions: "we could not
 * read this" is not smaller than zero, it is unknown, and pinning unknowns to the
 * bottom keeps them from masquerading as extremes.
 */
function compareNullable(a: number | null | undefined, b: number | null | undefined): number {
  if (a == null && b == null) return 0;
  if (a == null) return 1;
  if (b == null) return -1;
  return a - b;
}

/** Triage order: failed messages first, then most waiting, then by name. */
function triageOrder(a: Row, b: Row): number {
  return (
    (failedOf(b) ?? 0) - (failedOf(a) ?? 0) ||
    (b.main?.depth ?? 0) - (a.main?.depth ?? 0) ||
    a.name.localeCompare(b.name)
  );
}

const waiting = (row: Row) => row.main?.depth ?? 0;
const failed = (row: Row) => failedOf(row) ?? 0;
const unreadable = (row: Row) =>
  (row.main !== undefined && row.main.depth == null) || failedOf(row) === null;

interface QueueGroup {
  domain: string;
  rows: Row[];
  totalWaiting: number;
  totalFailed: number;
  /** Worst oldest-message age across the section's main queues, in seconds. */
  worstAgeSeconds: number;
  /** True when any depth read failed — "unknown" must not collapse into "quiet". */
  hasUnknownDepth: boolean;
}

function buildGroups(rows: Row[]): QueueGroup[] {
  const byDomain = new Map<string, Row[]>();
  for (const row of rows) {
    const bucket = byDomain.get(row.domain);
    if (bucket) bucket.push(row);
    else byDomain.set(row.domain, [row]);
  }
  return [...byDomain.entries()].map(([domain, members]) => ({
    domain,
    rows: members,
    totalWaiting: members.reduce((sum, row) => sum + waiting(row), 0),
    totalFailed: members.reduce((sum, row) => sum + failed(row), 0),
    worstAgeSeconds: members.reduce(
      (worst, row) => Math.max(worst, row.main?.oldestMessageAgeSeconds ?? 0),
      0
    ),
    hasUnknownDepth: members.some(unreadable),
  }));
}

const needsAttention = (group: QueueGroup) =>
  group.totalWaiting > 0 || group.totalFailed > 0 || group.hasUnknownDepth;

export function QueueTable({ queues, showDomain = true }: QueueTableProps) {
  const { t } = useI18n('settings');
  const [onlyNonEmpty, setOnlyNonEmpty] = useState(false);
  const [search, setSearch] = useState('');
  const [sort, setSort] = useState<{ column: SortColumn; direction: SortDirection } | null>(null);
  /** Per-section operator overrides on top of the computed defaults. */
  const [expandedOverrides, setExpandedOverrides] = useState<Record<string, boolean>>({});

  const prefix = useMemo(() => commonNamePrefix(queues.map((queue) => queue.name)), [queues]);
  const display = (name: string) => (prefix ? name.slice(prefix.length) : name);

  const allRows = useMemo<Row[]>(() => {
    // Paired within each domain: a main and its DLQ are always tagged the same.
    const byDomain = new Map<string, ManagedQueue[]>();
    for (const queue of queues) {
      const bucket = byDomain.get(queue.domain);
      if (bucket) bucket.push(queue);
      else byDomain.set(queue.domain, [queue]);
    }
    return [...byDomain.entries()].flatMap(([domain, members]) =>
      pairQueues(members).map((pair) => ({ ...pair, domain }))
    );
  }, [queues]);

  const cycleSort = (column: SortColumn) => {
    setSort((current) => {
      if (current?.column !== column) return { column, direction: 'asc' };
      if (current.direction === 'asc') return { column, direction: 'desc' };
      // Third click returns to the triage default.
      return null;
    });
  };

  const filtering = search.trim().length > 0 || onlyNonEmpty;

  const groups = useMemo(() => {
    const needle = search.trim().toLowerCase();
    let rows = allRows;
    // Search matches either half of the pair: searching for "-dlq" should still
    // find the row that carries it.
    if (needle)
      rows = rows.filter((row) =>
        [row.main?.name, ...rowDlqs(row).map((queue) => queue.name)].some((name) =>
          name?.toLowerCase().includes(needle)
        )
      );
    if (onlyNonEmpty) rows = rows.filter((row) => waiting(row) > 0 || failed(row) > 0);

    const sortRows = (members: Row[]) => {
      const sorted = [...members];
      if (!sort) return sorted.sort(triageOrder);
      const { column, direction } = sort;
      if (column === 'name') {
        sorted.sort((a, b) => a.name.localeCompare(b.name));
      } else {
        const value = VALUE[column];
        sorted.sort((a, b) => compareNullable(value(a), value(b)));
      }
      return direction === 'desc' ? sorted.reverse() : sorted;
    };

    const built = buildGroups(rows).map((group) => ({ ...group, rows: sortRows(group.rows) }));
    // Sections needing attention first — the collapsed view is a triage list — then
    // alphabetical so the quiet majority is scannable.
    built.sort(
      (a, b) =>
        Number(needsAttention(b)) - Number(needsAttention(a)) || a.domain.localeCompare(b.domain)
    );
    return built;
  }, [allRows, onlyNonEmpty, search, sort]);

  const isExpanded = (group: QueueGroup): boolean => {
    const override = expandedOverrides[group.domain];
    if (override !== undefined) return override;
    // A filter is a statement of what the operator wants to see, so matches open.
    if (filtering) return true;
    return needsAttention(group);
  };

  const toggle = (group: QueueGroup) =>
    setExpandedOverrides((current) => ({ ...current, [group.domain]: !isExpanded(group) }));

  const header = (column: SortColumn, label: string, numeric = false) => (
    <th
      scope="col"
      aria-sort={
        sort?.column === column
          ? sort.direction === 'asc'
            ? 'ascending'
            : 'descending'
          : undefined
      }
      className={`py-2 pr-3 font-medium ${numeric ? 'text-right' : 'text-left'}`}
    >
      <Button
        size="sm"
        variant="ghost"
        onPress={() => cycleSort(column)}
        aria-label={t('PLATFORM_OBSERVABILITY.QUEUES.SORT_BY', { column: label })}
      >
        {label}
        {sort?.column === column &&
          (sort.direction === 'asc' ? (
            <ArrowUp aria-hidden="true" className="ml-1 h-3 w-3" />
          ) : (
            <ArrowDown aria-hidden="true" className="ml-1 h-3 w-3" />
          ))}
      </Button>
    </th>
  );

  /** `null` means the read failed; rendering it as 0 would assert an empty queue. */
  const count = (value: number | null | undefined) =>
    value != null ? formatNumber(value) : t('PLATFORM_OBSERVABILITY.UNAVAILABLE');

  /** A cell that does not apply to this row (a failure destination has no source). */
  const notApplicable = (
    <span className="text-text-tertiary" title={t('PLATFORM_OBSERVABILITY.QUEUES.NO_SOURCE')}>
      <span aria-hidden="true">·</span>
      <span className="sr-only">{t('PLATFORM_OBSERVABILITY.QUEUES.NO_SOURCE')}</span>
    </span>
  );

  /** A muted placeholder cell with a spoken explanation. */
  const placeholder = (reason: string) => (
    <span className="text-text-tertiary" title={reason}>
      <span aria-hidden="true">·</span>
      <span className="sr-only">{reason}</span>
    </span>
  );

  const queueRow = (row: Row) => {
    const { main, pipeline } = row;
    const dlqs = rowDlqs(row);
    const failedCount = failedOf(row);
    const worstDlqAge = dlqs.reduce<number | null>(
      (worst, queue) =>
        queue.oldestMessageAgeSeconds != null
          ? Math.max(worst ?? 0, queue.oldestMessageAgeSeconds)
          : worst,
      null
    );
    // A pipeline row is labelled with the pipeline's name; the generated queue name
    // (with its hash) stays on hover.
    const label = pipeline ?? display(row.name);
    // Per-DLQ breakdown on hover, since a pipeline row sums two.
    const dlqTitle = dlqs
      .map((queue) => `${display(queue.name)}: ${count(queue.depth)}`)
      .join('\n');

    // "Oldest" only means something while work is waiting. An empty queue reads
    // "0s" on every row, which is noise that hides the one row that is not.
    let oldest: ReactNode;
    if (!main) oldest = notApplicable;
    else if (main.depth === 0)
      oldest = placeholder(t('PLATFORM_OBSERVABILITY.QUEUES.NOTHING_WAITING'));
    else
      oldest =
        formatDuration(main.oldestMessageAgeSeconds) || t('PLATFORM_OBSERVABILITY.UNAVAILABLE');

    const failedValue = (
      <>
        <span
          className={failedCount ? 'font-medium text-status-warning-text' : 'text-text-secondary'}
        >
          {count(failedCount)}
        </span>
        {failedCount ? (
          <span className="ml-1 text-xs text-text-secondary">{formatDuration(worstDlqAge)}</span>
        ) : null}
      </>
    );

    return (
      <tr key={row.name} className="border-t border-surface-border">
        <th
          scope="row"
          className={`max-w-[26rem] py-2 pr-3 text-left font-normal ${showDomain ? 'pl-8' : ''}`}
        >
          {/* Name truncates; the badge sits on the same line and never shrinks. */}
          <span className="flex min-w-0 items-center gap-2">
            <span className="truncate text-text" title={row.name}>
              {label}
            </span>
            {pipeline && (
              <Badge variant="default" className="shrink-0 whitespace-nowrap">
                {t('PLATFORM_OBSERVABILITY.QUEUES.PIPELINE')}
              </Badge>
            )}
            {!main && dlqs.length > 0 && (
              <Badge variant="default" className="shrink-0 whitespace-nowrap">
                {t('PLATFORM_OBSERVABILITY.QUEUES.FAILURE_DESTINATION')}
              </Badge>
            )}
          </span>
        </th>
        <td className="py-2 pr-3 text-right tabular-nums text-text">
          {main ? count(main.depth) : notApplicable}
        </td>
        <td className="py-2 pr-3 text-right tabular-nums text-text-secondary">
          {main ? count(main.inFlight) : notApplicable}
        </td>
        <td className="py-2 pr-3 text-right tabular-nums text-text-secondary">{oldest}</td>
        <td className="py-2 text-right tabular-nums">
          {dlqs.length === 0 ? (
            placeholder(t('PLATFORM_OBSERVABILITY.QUEUES.NO_DLQ'))
          ) : failedCount && row.failureSearch ? (
            // Non-empty: one click to the failed messages for exactly this row, where
            // they can be inspected and replayed.
            <Link
              to="/platform/observability/dlq"
              search={{ search: row.failureSearch }}
              title={dlqTitle}
              aria-label={t('PLATFORM_OBSERVABILITY.QUEUES.VIEW_FAILED', {
                count: failedCount,
                name: label,
              })}
              className="rounded underline decoration-dotted underline-offset-2 hover:decoration-solid focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
            >
              {failedValue}
            </Link>
          ) : (
            <span title={dlqTitle}>{failedValue}</span>
          )}
        </td>
      </tr>
    );
  };

  const groupHeader = (group: QueueGroup) => {
    const expanded = isExpanded(group);
    const label = domainLabel(t, group.domain);
    const quiet = !needsAttention(group);
    return (
      <tr className="border-t border-surface-border bg-surface-variant">
        <th colSpan={5} scope="colgroup" className="px-0 py-0 text-left font-normal">
          <button
            type="button"
            onClick={() => toggle(group)}
            aria-expanded={expanded}
            className="flex w-full flex-wrap items-center gap-2 px-2 py-2.5 text-left hover:bg-surface-bg-hover"
          >
            {expanded ? (
              <ChevronDown aria-hidden="true" className="h-4 w-4 text-text-secondary" />
            ) : (
              <ChevronRight aria-hidden="true" className="h-4 w-4 text-text-secondary" />
            )}
            <span className="text-sm font-medium text-text" title={group.domain}>
              {label}
            </span>
            <span className="text-xs text-text-secondary">
              {t('PLATFORM_OBSERVABILITY.QUEUES.GROUP_COUNT', { count: group.rows.length })}
            </span>
            {/* The rollup is what makes the collapsed row an answer: which services
                have work waiting, which have failures, and how stale. */}
            <span className="ml-auto flex items-center gap-3 text-xs tabular-nums">
              {group.hasUnknownDepth && (
                <span className="text-text-secondary">
                  {t('PLATFORM_OBSERVABILITY.QUEUES.GROUP_UNKNOWN_DEPTH')}
                </span>
              )}
              {group.totalFailed > 0 && (
                <span className="font-medium text-status-warning-text">
                  {t('PLATFORM_OBSERVABILITY.QUEUES.GROUP_FAILED', { count: group.totalFailed })}
                </span>
              )}
              {group.totalWaiting > 0 && (
                <span className="text-text">
                  {t('PLATFORM_OBSERVABILITY.QUEUES.GROUP_WAITING', {
                    count: group.totalWaiting,
                  })}
                </span>
              )}
              {quiet && (
                <span className="text-text-secondary">
                  {t('PLATFORM_OBSERVABILITY.QUEUES.GROUP_EMPTY')}
                </span>
              )}
              {group.worstAgeSeconds > 0 && (
                <span className="text-text-secondary">
                  {t('PLATFORM_OBSERVABILITY.QUEUES.GROUP_OLDEST', {
                    age: formatDuration(group.worstAgeSeconds),
                  })}
                </span>
              )}
            </span>
          </button>
        </th>
      </tr>
    );
  };

  const total = groups.reduce((sum, group) => sum + group.rows.length, 0);

  return (
    <Surface variant="card">
      <Surface.Header>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-medium text-text">
            {t('PLATFORM_OBSERVABILITY.QUEUES.TITLE')}
          </h3>
          <div className="flex flex-wrap items-center gap-2">
            <Input
              aria-label={t('PLATFORM_OBSERVABILITY.QUEUES.SEARCH')}
              placeholder={t('PLATFORM_OBSERVABILITY.QUEUES.SEARCH_PLACEHOLDER')}
              value={search}
              onChange={setSearch}
              size="sm"
            />
            {/* A toggle, announced as one: the label stays put and the pressed state
                says whether the filter is on, rather than the label flipping between
                the action and its opposite. */}
            <Button
              size="sm"
              variant={onlyNonEmpty ? 'secondary' : 'ghost'}
              aria-pressed={onlyNonEmpty}
              onPress={() => setOnlyNonEmpty((value) => !value)}
            >
              {t('PLATFORM_OBSERVABILITY.QUEUES.SHOW_NON_EMPTY')}
            </Button>
          </div>
        </div>
        <p className="mt-1 text-xs text-text-secondary">
          {t('PLATFORM_OBSERVABILITY.QUEUES.AGE_LAG_NOTE')}
          {prefix && <> {t('PLATFORM_OBSERVABILITY.QUEUES.PREFIX_NOTE', { prefix })}</>}
        </p>
      </Surface.Header>
      <Surface.Body>
        {total === 0 ? (
          <p className="py-6 text-center text-sm text-text-secondary">
            {filtering
              ? t('PLATFORM_OBSERVABILITY.QUEUES.NO_MATCH')
              : t('PLATFORM_OBSERVABILITY.QUEUES.NONE')}
          </p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <caption className="sr-only">{t('PLATFORM_OBSERVABILITY.QUEUES.CAPTION')}</caption>
              <thead>
                <tr className="text-xs text-text-secondary">
                  {header('name', t('PLATFORM_OBSERVABILITY.QUEUES.NAME'))}
                  {header('depth', t('PLATFORM_OBSERVABILITY.QUEUES.WAITING'), true)}
                  {header('inFlight', t('PLATFORM_OBSERVABILITY.QUEUES.IN_FLIGHT'), true)}
                  {header('oldest', t('PLATFORM_OBSERVABILITY.QUEUES.OLDEST'), true)}
                  {header('failed', t('PLATFORM_OBSERVABILITY.QUEUES.FAILED'), true)}
                </tr>
              </thead>
              {showDomain ? (
                groups.map((group) => (
                  <tbody key={group.domain}>
                    {groupHeader(group)}
                    {isExpanded(group) && group.rows.map(queueRow)}
                  </tbody>
                ))
              ) : (
                <tbody>{groups.flatMap((group) => group.rows.map(queueRow))}</tbody>
              )}
            </table>
          </div>
        )}
      </Surface.Body>
    </Surface>
  );
}
