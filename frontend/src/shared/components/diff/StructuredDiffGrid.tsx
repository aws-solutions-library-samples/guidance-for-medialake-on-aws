/**
 * StructuredDiffGrid — the universal 2..N structured compare.
 *
 * One field per row, one column per version, cells coloured by how they differ
 * from their baseline. The baseline is the reader's choice:
 *
 *   Since oldest   every column vs. the leftmost  — "what is different from then"
 *   Step by step   every column vs. its left      — "what did each version change"
 *
 * A field that changed and then reverted is invisible in the first mode and
 * plain in the second, which is why both exist and why it is a toggle here
 * rather than a prop the caller decides once.
 *
 * Columns can be reordered from their headers. "Left" then means the column to
 * the left, not the chronologically previous version — the label says "vs. left"
 * so the meaning stays honest when the order is not chronological.
 *
 * Long text cells offer "expand": a character-level Monaco diff of that one field
 * between the cell and its baseline. The two diff idioms compose — this grid says
 * WHICH fields changed, Monaco says exactly HOW a long one did.
 *
 * Colours are the shared `--diff-*` tokens, so a cell here and a line in Monaco
 * read as the same kind of change.
 */

import { lazy, Suspense, useMemo, useState, type ReactNode } from 'react';
import { clsx } from 'clsx';
import { ChevronLeft, ChevronRight, Maximize2, X } from 'lucide-react';
import { useI18n } from '@/i18n';
import {
  Button,
  SegmentedGroup,
  Segment,
  Spinner,
  Switch,
} from '@/shared/components/ui/primitives';
import {
  changedRows,
  compareVersions,
  formatLeaf,
  isLongText,
  type DiffBaseline,
  type DiffCell,
  type DiffRow,
  type DiffVersion,
} from '@/shared/diff/structuredDiff';

const DiffViewer = lazy(() =>
  import('./DiffViewer').then((module) => ({ default: module.DiffViewer }))
);

export interface StructuredDiffGridProps<Meta> {
  /** Versions in display order; the first is the initial baseline. */
  versions: DiffVersion<Meta>[];
  /** Render a column header from its meta — who, when, which version. */
  renderHeader: (meta: Meta, index: number) => ReactNode;
  /** Initial baseline mode. Defaults to step-by-step for 3+ columns. */
  defaultBaseline?: DiffBaseline;
  /** Let the reader reorder columns from their headers (default true). */
  reorderable?: boolean;
  /** Start with the changed-only filter on (default true). */
  defaultChangedOnly?: boolean;
  /** Let the caller react to a reorder (e.g. to persist selection order). */
  onReorder?: (ids: string[]) => void;
  /**
   * Present a cell's value. Defaults to `formatLeaf`; a domain with a better
   * glyph for its values (a permission matrix showing ✓ / —) supplies its own.
   * Receives the row path so a renderer can vary by field.
   */
  renderValue?: (value: unknown, path: string) => ReactNode;
  /** Only show rows whose path passes; the caller's grouping (tabs, sections). */
  rowFilter?: (path: string) => boolean;
  /**
   * Hide the ADDED / REMOVED / CHANGED word in cells (default shown). A domain
   * whose values are self-describing — a permission matrix's ✓ / — — reads
   * better with the cell colour alone; "ADDED ✓" says the same thing twice.
   */
  hideStatusMarks?: boolean;
  className?: string;
}

/**
 * Cell styling by status.
 *
 * Each change kind gets a HUE (green / red / amber) and a solid left bar, not
 * just a translucent wash. The grid sits inside a glass modal over whatever page
 * is behind it, and a 14%-alpha wash composited over a blue asset image came out
 * as an arbitrary blue — the kind of change was unreadable and the tint looked
 * like a transparency bug. Colour is mixed into the raised surface, so the
 * result is a known colour regardless of the backdrop.
 */
function statusClasses(cell: DiffCell): string {
  const bar = 'border-l-[3px]';
  switch (cell.status) {
    case 'added':
      return clsx(
        bar,
        'border-l-[var(--dt-status-success-text)]',
        'bg-[color-mix(in_srgb,var(--dt-status-success-text)_22%,var(--surface-raised-bg))]'
      );
    case 'removed':
      return clsx(
        bar,
        'border-l-[var(--dt-status-error-text)]',
        'bg-[color-mix(in_srgb,var(--dt-status-error-text)_22%,var(--surface-raised-bg))]',
        'line-through decoration-[var(--dt-status-error-text)] decoration-2'
      );
    case 'modified':
      return cell.subtle
        ? clsx(
            bar,
            'border-l-[var(--dt-status-warning-text)]/50',
            'bg-[color-mix(in_srgb,var(--dt-status-warning-text)_10%,var(--surface-raised-bg))]'
          )
        : clsx(
            bar,
            'border-l-[var(--dt-status-warning-text)]',
            'bg-[color-mix(in_srgb,var(--dt-status-warning-text)_22%,var(--surface-raised-bg))]'
          );
    default:
      return 'border-l-[3px] border-l-transparent';
  }
}

/** The status glyph a screen reader gets and a sighted reader can scan for. */
function StatusMark({ cell, t }: { cell: DiffCell; t: (k: string) => string }) {
  const label: Record<DiffCell['status'], string> = {
    baseline: '',
    unchanged: '',
    added: t('DIFF.STATUS.ADDED'),
    removed: t('DIFF.STATUS.REMOVED'),
    modified: cell.subtle ? t('DIFF.STATUS.SUBTLE') : t('DIFF.STATUS.MODIFIED'),
  };
  if (!label[cell.status]) return null;
  const tone =
    cell.status === 'added'
      ? 'text-[var(--dt-status-success-text)]'
      : cell.status === 'removed'
        ? 'text-[var(--dt-status-error-text)]'
        : 'text-[var(--dt-status-warning-text)]';
  return (
    <span className={clsx('mr-1 inline-block text-[9px] font-bold uppercase tracking-wide', tone)}>
      {label[cell.status]}
    </span>
  );
}

/** A primitive-array cell rendered as its set delta: kept, −removed, +added. */
function SetDeltaValue({ cell }: { cell: DiffCell }) {
  const delta = cell.setDelta!;
  const current = Array.isArray(cell.value) ? cell.value : [];
  const added = new Set(delta.added.map((v) => JSON.stringify(v)));
  return (
    <span className="flex flex-wrap gap-1">
      {delta.removed.map((v, i) => (
        <span key={`r${i}`} className="rounded bg-[var(--diff-removed-line-bg)] px-1 line-through">
          {formatLeaf(v)}
        </span>
      ))}
      {current.map((v, i) => (
        <span
          key={`c${i}`}
          className={clsx(
            'rounded px-1',
            added.has(JSON.stringify(v))
              ? 'bg-[color-mix(in_srgb,var(--dt-status-success-text)_30%,var(--surface-raised-bg))] font-medium'
              : 'bg-surface-variant'
          )}
        >
          {formatLeaf(v)}
        </span>
      ))}
    </span>
  );
}

export function StructuredDiffGrid<Meta>({
  versions,
  renderHeader,
  defaultBaseline,
  reorderable = true,
  defaultChangedOnly = true,
  onReorder,
  renderValue,
  rowFilter,
  hideStatusMarks = false,
  className,
}: StructuredDiffGridProps<Meta>) {
  const { t } = useI18n(['common']);
  const [order, setOrder] = useState<string[]>(() => versions.map((v) => v.id));
  const [baseline, setBaseline] = useState<DiffBaseline>(
    defaultBaseline ?? (versions.length > 2 ? 'previous' : 'first')
  );
  const [changedOnly, setChangedOnly] = useState(defaultChangedOnly);
  const [hideSubtle, setHideSubtle] = useState(false);
  const [expanded, setExpanded] = useState<{ path: string; col: number } | null>(null);

  // Column order is the reader's; missing/new ids (versions prop changed) fall
  // back to the prop order so a stale order never hides a column.
  const ordered = useMemo(() => {
    const byId = new Map(versions.map((v) => [v.id, v]));
    const kept = order.map((id) => byId.get(id)).filter((v): v is DiffVersion<Meta> => !!v);
    const missing = versions.filter((v) => !order.includes(v.id));
    return [...kept, ...missing];
  }, [versions, order]);

  const matrix = useMemo(() => compareVersions(ordered, { baseline }), [ordered, baseline]);
  const rows: DiffRow[] = useMemo(() => {
    const base = changedOnly ? changedRows(matrix, hideSubtle) : matrix.rows;
    return rowFilter ? base.filter((r) => rowFilter(r.path)) : base;
  }, [matrix, changedOnly, hideSubtle, rowFilter]);

  const move = (index: number, dir: -1 | 1) => {
    const next = ordered.map((v) => v.id);
    const j = index + dir;
    if (j < 0 || j >= next.length) return;
    [next[index], next[j]] = [next[j], next[index]];
    setOrder(next);
    onReorder?.(next);
  };

  const baselineIndexFor = (col: number) => (baseline === 'first' ? 0 : col - 1);
  const expandedRow = expanded ? matrix.rows.find((r) => r.path === expanded.path) : undefined;
  const expandedCell = expandedRow && expanded ? expandedRow.cells[expanded.col] : undefined;
  const expandedBase =
    expandedRow && expanded ? expandedRow.cells[baselineIndexFor(expanded.col)] : undefined;

  const colCount = ordered.length;

  return (
    <div className={clsx('flex flex-col gap-2', className)} data-testid="structured-diff">
      {/* Toolbar */}
      <div className="flex flex-wrap items-center gap-3 text-[11px]">
        <SegmentedGroup
          aria-label={t('DIFF.BASELINE_LABEL')}
          value={baseline}
          onChange={(v) => setBaseline(v as DiffBaseline)}
          data-testid="diff-baseline"
          className="gap-0.5"
        >
          <Segment value="first" data-testid="diff-baseline-first" className="px-2 py-1">
            {t('DIFF.BASELINE_FIRST')}
          </Segment>
          <Segment value="previous" data-testid="diff-baseline-previous" className="px-2 py-1">
            {t('DIFF.BASELINE_PREVIOUS')}
          </Segment>
        </SegmentedGroup>
        <Switch isSelected={changedOnly} onChange={setChangedOnly} data-testid="diff-changed-only">
          {t('DIFF.CHANGED_ONLY', { count: matrix.changedCount })}
        </Switch>
        {changedOnly && (
          <Switch isSelected={hideSubtle} onChange={setHideSubtle} data-testid="diff-hide-subtle">
            {t('DIFF.HIDE_SUBTLE')}
          </Switch>
        )}
      </div>

      {/* Grid */}
      {/* Raised tier: an opaque object resting ON the glass modal, so every cell
          below composites against a known colour rather than the page behind. */}
      <div className="overflow-x-auto rounded-lg border border-[var(--surface-raised-border)] bg-[var(--surface-raised-bg)]">
        <table className="w-full table-fixed border-collapse text-[11px]" data-testid="diff-grid">
          <colgroup>
            <col style={{ width: '18%' }} />
            {ordered.map((v) => (
              <col key={v.id} style={{ width: `${82 / colCount}%` }} />
            ))}
          </colgroup>
          <thead>
            <tr className="border-b border-[var(--surface-raised-border)]">
              <th className="sticky left-0 z-10 bg-[var(--surface-raised-bg)] p-2 text-left font-medium text-text-secondary">
                {t('DIFF.FIELD')}
              </th>
              {ordered.map((v, i) => (
                <th
                  key={v.id}
                  className="p-2 text-left align-top font-normal"
                  data-testid={`diff-col-${v.id}`}
                >
                  <div className="flex items-start gap-1">
                    {reorderable && (
                      <button
                        type="button"
                        onClick={() => move(i, -1)}
                        disabled={i === 0}
                        aria-label={t('DIFF.MOVE_LEFT')}
                        className="rounded p-0.5 text-text-tertiary hover:text-text disabled:opacity-30"
                      >
                        <ChevronLeft className="h-3 w-3" />
                      </button>
                    )}
                    <div className="min-w-0 flex-1">
                      {renderHeader(v.meta, i)}
                      <p className="mt-0.5 text-[9px] uppercase tracking-wide text-text-tertiary">
                        {i === 0
                          ? t('DIFF.IS_BASELINE')
                          : baseline === 'first'
                            ? t('DIFF.VS_FIRST')
                            : t('DIFF.VS_LEFT')}
                      </p>
                    </div>
                    {reorderable && (
                      <button
                        type="button"
                        onClick={() => move(i, 1)}
                        disabled={i === colCount - 1}
                        aria-label={t('DIFF.MOVE_RIGHT')}
                        className="rounded p-0.5 text-text-tertiary hover:text-text disabled:opacity-30"
                      >
                        <ChevronRight className="h-3 w-3" />
                      </button>
                    )}
                  </div>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.length === 0 ? (
              <tr>
                <td colSpan={colCount + 1} className="p-4 text-center text-text-tertiary">
                  {changedOnly ? t('DIFF.NO_CHANGES') : t('DIFF.NO_FIELDS')}
                </td>
              </tr>
            ) : (
              rows.map((row) => (
                <tr
                  key={row.path}
                  className={clsx(
                    'border-t border-[var(--diff-border)]',
                    row.subtleOnly && 'opacity-80'
                  )}
                  data-testid={`diff-row-${row.path}`}
                >
                  <th
                    scope="row"
                    className="sticky left-0 z-10 bg-[var(--surface-raised-bg)] p-2 text-left align-top font-mono text-[10px] font-medium text-text-secondary"
                  >
                    {row.path || '·'}
                  </th>
                  {row.cells.map((cell, col) => {
                    const long = isLongText(cell.value);
                    return (
                      <td
                        key={col}
                        className={clsx('p-2 align-top text-text', statusClasses(cell))}
                        data-status={cell.status}
                      >
                        <div className="flex items-start gap-1">
                          <div className="min-w-0 flex-1 break-words whitespace-pre-wrap">
                            {!hideStatusMarks && <StatusMark cell={cell} t={t} />}
                            {cell.setDelta ? (
                              <SetDeltaValue cell={cell} />
                            ) : cell.present ? (
                              <span className={clsx(long && 'line-clamp-4')}>
                                {renderValue
                                  ? renderValue(cell.value, row.path)
                                  : formatLeaf(cell.value, cell.present)}
                              </span>
                            ) : (
                              <span className="text-text-tertiary">{t('DIFF.ABSENT')}</span>
                            )}
                          </div>
                          {long && col > 0 && cell.status === 'modified' && (
                            <button
                              type="button"
                              onClick={() => setExpanded({ path: row.path, col })}
                              aria-label={t('DIFF.EXPAND')}
                              className="shrink-0 rounded p-0.5 text-text-tertiary hover:text-primary"
                              data-testid={`diff-expand-${row.path}-${col}`}
                            >
                              <Maximize2 className="h-3 w-3" />
                            </button>
                          )}
                        </div>
                      </td>
                    );
                  })}
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>

      {/* Character-level text diff for one long field. */}
      {expanded && expandedCell && expandedBase && (
        <div
          className="rounded-lg border border-[var(--diff-border)]"
          data-testid="diff-text-expansion"
        >
          <div className="flex items-center justify-between border-b border-[var(--diff-border)] px-2 py-1">
            <span className="font-mono text-[10px] text-text-secondary">{expanded.path}</span>
            <Button
              variant="ghost"
              size="sm"
              onPress={() => setExpanded(null)}
              aria-label={t('DIFF.COLLAPSE')}
            >
              <X className="h-3 w-3" />
            </Button>
          </div>
          <Suspense
            fallback={
              <div className="flex justify-center py-6">
                <Spinner size="sm" />
              </div>
            }
          >
            <DiffViewer
              original={formatLeaf(expandedBase.value, expandedBase.present)}
              modified={formatLeaf(expandedCell.value, expandedCell.present)}
              language="plaintext"
              height={260}
            />
          </Suspense>
        </div>
      )}
    </div>
  );
}
