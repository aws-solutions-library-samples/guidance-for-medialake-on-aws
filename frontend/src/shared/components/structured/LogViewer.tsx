/**
 * LogViewer — log lines as rows a reader can scan, instead of text to decode.
 *
 * Every line is parsed once (`parseLogLine`) and drawn as time · level · the
 * sentence. What the call site attached opens under the row as a tree; the
 * identity fields that repeat on every line of an invocation stay folded away.
 * Runtime lines are muted, and metrics datapoints are hidden until asked for.
 *
 * What this component owns: parsing, the row layout, the level filter, the view
 * toggles, copy and download. What it deliberately does NOT own: fetching,
 * searching and paging. Those are the caller's, passed in through `controls`,
 * because "which lines exist" is a server question (a text search pushed down to
 * the log store) while "which of the loaded lines to show" is a view question.
 *
 * The level filter is that second kind — it narrows the lines ALREADY LOADED and
 * says so ("showing N of M loaded lines"), so it cannot be mistaken for a search
 * of the whole log.
 *
 * Long lists are windowed with the virtual list the app already uses. Short ones
 * render plainly, so a handful of lines costs no scroll machinery.
 */

import { useMemo, useRef, useState, type ReactNode } from 'react';
import { useVirtualizer } from '@tanstack/react-virtual';
import { ChevronDown, ChevronRight } from 'lucide-react';
import { clsx } from 'clsx';
import { Button, ToggleButton } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { JsonView } from './JsonView';
import { CopyTextButton, DownloadTextButton } from './textActions';
import {
  LOG_LEVELS,
  countLogLevels,
  formatLogInstant,
  formatLogTime,
  parseLogLine,
  splitLogEvent,
  type LogLevel,
  type LogTimeZone,
  type ParsedLogLine,
} from './logLine';

/** Above this many visible rows the list is windowed. */
const VIRTUALIZE_ABOVE = 200;
const ROW_ESTIMATE_PX = 24;
const OVERSCAN = 12;

export interface LogViewerLine {
  /** Epoch milliseconds, or `null` when the line carries no time. */
  timestamp: number | null;
  /** The raw line. */
  message: string;
}

export interface LogViewerProps {
  lines: readonly LogViewerLine[];
  /**
   * The caller's own controls (a server-side search box, an order toggle),
   * placed at the start of the toolbar.
   */
  controls?: ReactNode;
  /** A status marker at the end of the toolbar, e.g. "following". */
  status?: ReactNode;
  /** Shown in place of the list when there are no lines at all. */
  emptyState?: ReactNode;
  /** File name offered by Download. */
  downloadName?: string;
  /** Names the list to assistive tech. */
  ariaLabel?: string;
  /** CSS max-height of the scrolling list. */
  maxHeight?: string;
}

interface Row {
  /** Position in `lines`, stable across filtering. */
  index: number;
  timestamp: number | null;
  parsed: ParsedLogLine;
}

type Translate = ReturnType<typeof useI18n>['t'];

/** Level → text colour and left rail. Only a problem takes a status colour. */
const LEVEL_STYLE: Record<LogLevel, { text: string; rail: string }> = {
  error: { text: 'text-danger', rail: 'border-l-danger' },
  warning: { text: 'text-status-warning-text', rail: 'border-l-warning' },
  info: { text: 'text-text-secondary', rail: 'border-l-transparent' },
  debug: { text: 'text-text-tertiary', rail: 'border-l-transparent' },
  unknown: { text: 'text-text-tertiary', rail: 'border-l-transparent' },
};

const LEVEL_KEY: Record<LogLevel, string> = {
  error: 'ERROR',
  warning: 'WARNING',
  info: 'INFO',
  debug: 'DEBUG',
  unknown: 'OTHER',
};

/** A row has something to open when the line carried more than its sentence. */
function hasDetails(parsed: ParsedLogLine): boolean {
  return (
    parsed.kind === 'metrics' ||
    Boolean(parsed.stack?.length) ||
    Object.keys(parsed.fields).length > 0 ||
    Object.keys(parsed.identity).length > 0
  );
}

export function LogViewer({
  lines,
  controls,
  status,
  emptyState,
  downloadName = 'logs.log',
  ariaLabel,
  maxHeight = '60vh',
}: LogViewerProps) {
  const { t } = useI18n('common');
  const [levels, setLevels] = useState<ReadonlySet<LogLevel>>(new Set());
  const [showMetrics, setShowMetrics] = useState(false);
  const [showTimestamps, setShowTimestamps] = useState(true);
  const [zone, setZone] = useState<LogTimeZone>('local');
  const [wrap, setWrap] = useState(true);
  const [expanded, setExpanded] = useState<ReadonlySet<number>>(new Set());

  // Parsing is the expensive part (a JSON.parse per line) and a tail re-renders
  // on every poll, so it is keyed on the lines themselves.
  const rows = useMemo<Row[]>(
    () =>
      // One event can hold several records (see `splitLogEvent`); each becomes
      // its own row, with the event's time, so levels and fields read per record.
      lines
        .flatMap((line) =>
          splitLogEvent(line.message).map((message) => ({ timestamp: line.timestamp, message }))
        )
        .map((line, index) => ({
          index,
          timestamp: line.timestamp,
          parsed: parseLogLine(line.message),
        })),
    [lines]
  );

  const counts = useMemo(() => countLogLevels(rows.map((row) => row.parsed)), [rows]);
  const metricsCount = useMemo(
    () => rows.filter((row) => row.parsed.kind === 'metrics').length,
    [rows]
  );

  const visible = useMemo(
    () =>
      rows.filter((row) => {
        if (row.parsed.kind === 'metrics' && !showMetrics) return false;
        return levels.size === 0 || levels.has(row.parsed.level);
      }),
    [rows, levels, showMetrics]
  );

  const toggleLevel = (level: LogLevel) =>
    setLevels((current) => {
      const next = new Set(current);
      if (next.has(level)) next.delete(level);
      else next.add(level);
      return next;
    });

  const toggleExpanded = (index: number) =>
    setExpanded((current) => {
      const next = new Set(current);
      if (next.has(index)) next.delete(index);
      else next.add(index);
      return next;
    });

  // Copy and download hand over what is on screen, as it was written: a raw
  // line pastes into a log search or a bug report unchanged.
  const visibleText = () => visible.map((row) => row.parsed.raw.trimEnd()).join('\n');

  const narrowed = visible.length !== rows.length;

  return (
    <div className="space-y-2" data-testid="log-viewer">
      <div className="flex flex-wrap items-center gap-2">
        {controls}
        <Button
          variant="outline"
          size="sm"
          onPress={() => setShowTimestamps((value) => !value)}
          aria-pressed={showTimestamps}
          data-testid="log-timestamp-toggle"
        >
          {t('STRUCTURED.LOG.TIMESTAMPS')}
        </Button>
        {showTimestamps && (
          <Button
            variant="outline"
            size="sm"
            onPress={() => setZone((value) => (value === 'local' ? 'utc' : 'local'))}
            aria-label={t('STRUCTURED.LOG.ZONE_TOGGLE')}
            data-testid="log-zone-toggle"
          >
            {zone === 'local' ? t('STRUCTURED.LOG.ZONE_LOCAL') : t('STRUCTURED.LOG.ZONE_UTC')}
          </Button>
        )}
        <Button
          variant="outline"
          size="sm"
          onPress={() => setWrap((value) => !value)}
          aria-pressed={wrap}
          data-testid="log-wrap-toggle"
        >
          {t('STRUCTURED.LOG.WRAP')}
        </Button>
        {rows.length > 0 && (
          <>
            <CopyTextButton text={visibleText} data-testid="log-copy" />
            <DownloadTextButton
              text={visibleText}
              filename={downloadName}
              data-testid="log-download"
            />
          </>
        )}
        {status}
      </div>

      {rows.length > 0 && (
        <div
          className="flex flex-wrap items-center gap-1.5"
          role="group"
          aria-label={t('STRUCTURED.LOG.LEVEL_FILTER')}
        >
          {LOG_LEVELS.map((level) => (
            <ToggleButton
              key={level}
              size="sm"
              isSelected={levels.has(level)}
              onChange={() => toggleLevel(level)}
              // A level with no loaded lines cannot narrow anything.
              isDisabled={counts[level] === 0 && !levels.has(level)}
              className="rounded-md px-2 py-0.5 text-xs"
              data-testid={`log-level-${level}`}
            >
              {t(`STRUCTURED.LOG.LEVELS.${LEVEL_KEY[level]}`)}
              <span className="tabular-nums opacity-80">{counts[level]}</span>
            </ToggleButton>
          ))}
          {metricsCount > 0 && (
            <ToggleButton
              size="sm"
              isSelected={showMetrics}
              onChange={setShowMetrics}
              className="rounded-md px-2 py-0.5 text-xs"
              data-testid="log-metrics-toggle"
            >
              {t('STRUCTURED.LOG.METRICS')}
              <span className="tabular-nums opacity-80">{metricsCount}</span>
            </ToggleButton>
          )}
          {narrowed && (
            <span className="text-xs text-text-secondary" data-testid="log-showing">
              {t('STRUCTURED.LOG.SHOWING', { shown: visible.length, total: rows.length })}
            </span>
          )}
        </div>
      )}

      {rows.length === 0 ? (
        emptyState
      ) : visible.length === 0 ? (
        <p className="py-2 text-sm text-text-secondary" data-testid="log-no-level-match">
          {t('STRUCTURED.LOG.NO_LEVEL_MATCH')}
        </p>
      ) : (
        <LogRows
          rows={visible}
          expanded={expanded}
          onToggle={toggleExpanded}
          showTimestamps={showTimestamps}
          zone={zone}
          wrap={wrap}
          maxHeight={maxHeight}
          ariaLabel={ariaLabel ?? t('STRUCTURED.LOG.LIST_LABEL')}
          t={t}
        />
      )}
    </div>
  );
}

// Rows

interface LogRowsProps {
  rows: Row[];
  expanded: ReadonlySet<number>;
  onToggle: (index: number) => void;
  showTimestamps: boolean;
  zone: LogTimeZone;
  wrap: boolean;
  maxHeight: string;
  ariaLabel: string;
  t: Translate;
}

const LIST_CLASS =
  'overflow-auto rounded-md bg-[var(--surface-bg)] py-1 font-mono text-xs text-text';

function LogRows(props: LogRowsProps) {
  const { rows, maxHeight, ariaLabel } = props;
  // Two components rather than one conditional hook: the virtualizer is only
  // mounted for a list long enough to need it.
  if (rows.length > VIRTUALIZE_ABOVE) return <VirtualLogRows {...props} />;
  return (
    <ol className={LIST_CLASS} style={{ maxHeight }} aria-label={ariaLabel} data-testid="log-lines">
      {rows.map((row) => (
        <li key={row.index}>
          <LogRow row={row} {...props} />
        </li>
      ))}
    </ol>
  );
}

function VirtualLogRows(props: LogRowsProps) {
  const { rows, maxHeight, ariaLabel } = props;
  const scrollRef = useRef<HTMLDivElement>(null);
  const virtualizer = useVirtualizer({
    count: rows.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => ROW_ESTIMATE_PX,
    overscan: OVERSCAN,
    getItemKey: (index) => rows[index]?.index ?? index,
  });

  return (
    <div ref={scrollRef} className={LIST_CLASS} style={{ maxHeight }} data-testid="log-lines">
      <ol
        className="relative w-full"
        style={{ height: virtualizer.getTotalSize() }}
        aria-label={ariaLabel}
      >
        {virtualizer.getVirtualItems().map((item) => (
          <li
            key={item.key}
            data-index={item.index}
            // Rows vary in height (wrapped text, an opened row), so each is measured.
            ref={virtualizer.measureElement}
            className="absolute left-0 top-0 w-full"
            style={{ transform: `translateY(${item.start}px)` }}
          >
            <LogRow row={rows[item.index]} {...props} />
          </li>
        ))}
      </ol>
    </div>
  );
}

interface LogRowProps extends Omit<LogRowsProps, 'rows' | 'maxHeight' | 'ariaLabel'> {
  row: Row;
}

function LogRow({ row, expanded, onToggle, showTimestamps, zone, wrap, t }: LogRowProps) {
  const { parsed, timestamp, index } = row;
  const open = expanded.has(index);
  const openable = hasDetails(parsed);
  const style = LEVEL_STYLE[parsed.level];
  const muted = parsed.kind === 'platform' || parsed.kind === 'metrics';

  return (
    <div
      className={clsx('border-l-2 px-2', style.rail)}
      data-testid="log-row"
      data-kind={parsed.kind}
      data-level={parsed.level}
    >
      <div className="flex items-start gap-2 py-0.5">
        {openable ? (
          <button
            type="button"
            onClick={() => onToggle(index)}
            aria-expanded={open}
            aria-label={open ? t('STRUCTURED.LOG.HIDE_DETAILS') : t('STRUCTURED.LOG.SHOW_DETAILS')}
            className="mt-0.5 shrink-0 rounded text-text-secondary hover:text-text focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
            data-testid="log-row-toggle"
          >
            {open ? (
              <ChevronDown size={12} aria-hidden="true" />
            ) : (
              <ChevronRight size={12} aria-hidden="true" />
            )}
          </button>
        ) : (
          <span className="w-3 shrink-0" aria-hidden="true" />
        )}

        {showTimestamps && (
          <time
            className="shrink-0 tabular-nums text-text-tertiary"
            dateTime={formatLogInstant(timestamp) ?? undefined}
            title={formatLogInstant(timestamp) ?? undefined}
          >
            {formatLogTime(timestamp, zone)}
          </time>
        )}

        {parsed.kind === 'structured' && (
          <span
            className={clsx('w-12 shrink-0 font-semibold uppercase', style.text)}
            data-testid="log-row-level"
          >
            {t(`STRUCTURED.LOG.LEVEL_TAGS.${LEVEL_KEY[parsed.level]}`)}
          </span>
        )}
        {parsed.kind === 'platform' && (
          <span className="shrink-0 uppercase text-text-tertiary">
            {t('STRUCTURED.LOG.RUNTIME')}
          </span>
        )}
        {parsed.kind === 'metrics' && (
          <span className="shrink-0 uppercase text-text-tertiary">
            {t('STRUCTURED.LOG.METRICS')}
          </span>
        )}

        <span
          className={clsx(
            'min-w-0 flex-1',
            wrap ? 'whitespace-pre-wrap break-words' : 'truncate',
            muted ? 'text-text-tertiary' : parsed.level === 'error' && 'text-danger'
          )}
          data-testid="log-row-message"
        >
          {parsed.kind === 'platform' && parsed.platformEvent === 'REPORT' ? (
            <ReportMetrics parsed={parsed} />
          ) : (
            parsed.message
          )}
          {parsed.exceptionName && <span className="ml-2 text-danger">{parsed.exceptionName}</span>}
          {parsed.location && <span className="ml-2 text-text-tertiary">{parsed.location}</span>}
        </span>
      </div>

      {open && <LogRowDetails parsed={parsed} t={t} />}
    </div>
  );
}

/** A Lambda REPORT line as labelled measurements instead of a tab-separated run. */
function ReportMetrics({ parsed }: { parsed: ParsedLogLine }) {
  const metrics = parsed.platformMetrics ?? [];
  if (metrics.length === 0) return <>{parsed.message}</>;
  return (
    <span className="inline-flex flex-wrap gap-x-3 gap-y-0.5">
      <span>{parsed.platformEvent}</span>
      {metrics.map((metric) => (
        <span key={metric.name}>
          {metric.name} <span className="text-text-secondary">{metric.value}</span>
        </span>
      ))}
    </span>
  );
}

function LogRowDetails({ parsed, t }: { parsed: ParsedLogLine; t: Translate }) {
  const hasFields = Object.keys(parsed.fields).length > 0;
  const hasIdentity = Object.keys(parsed.identity).length > 0;

  return (
    <div
      className="mb-1 ml-5 space-y-2 rounded-md border border-border bg-surface p-2"
      data-testid="log-row-details"
    >
      {parsed.stack && (
        <div>
          <div className="mb-1 font-sans text-[11px] text-text-secondary">
            {t('STRUCTURED.LOG.STACK')}
          </div>
          <pre
            className="max-h-64 overflow-auto whitespace-pre-wrap break-words text-text"
            data-testid="log-row-stack"
          >
            {parsed.stack.join('\n')}
          </pre>
        </div>
      )}

      {hasFields && (
        <div>
          <div className="mb-1 font-sans text-[11px] text-text-secondary">
            {t('STRUCTURED.LOG.FIELDS')}
          </div>
          <JsonView value={parsed.fields} expandDepth={2} ariaLabel={t('STRUCTURED.LOG.FIELDS')} />
        </div>
      )}

      {/* Identity repeats on every line of the invocation, so it stays folded:
          it is here for the one time somebody needs a request id. */}
      {hasIdentity && (
        <details data-testid="log-row-identity">
          <summary className="cursor-pointer font-sans text-[11px] text-text-secondary">
            {t('STRUCTURED.LOG.IDENTITY')}
          </summary>
          <div className="mt-1">
            <JsonView
              value={parsed.identity}
              expandDepth={1}
              ariaLabel={t('STRUCTURED.LOG.IDENTITY')}
            />
          </div>
        </details>
      )}

      <div className="font-sans">
        <CopyTextButton
          text={parsed.raw.trimEnd()}
          label={t('STRUCTURED.LOG.COPY_LINE')}
          data-testid="log-row-copy"
        />
      </div>
    </div>
  );
}
