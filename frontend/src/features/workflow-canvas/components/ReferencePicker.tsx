/**
 * ReferencePicker — "use a value from an upstream node".
 *
 * The real coupling between two nodes is not the edge; it is the 2,646
 * `{{nodes.<alias>.output.<path>}}` references the shipped pipelines write into
 * node parameters. Until now those were hand-typed against prose: the author had
 * to read a 600-character output description, guess the path, and find out at
 * runtime whether `output.segmnets` existed. Nothing on the canvas listed the
 * fields.
 *
 * This lists them — per upstream node, from that node's declared `output_schema`
 * — and inserts the exact string. A field nobody declared cannot be offered,
 * which is what makes `output_schema` worth authoring, and why the picker says so
 * when a producer has none.
 *
 * Reachability, not the whole graph: only nodes UPSTREAM of the one being edited
 * are offered, walked backwards over the edges, because a reference to a node
 * that has not run yet resolves to nothing.
 */

import { memo, useMemo, useState } from 'react';
import { nodeReference } from '../utils/nodeReference';
import { formatRelativeTime } from '@/shared/utils/format';
import { useLastRunPipelineId } from '../context/lastRunContext';
import { useLastRun, useLastRunSamples } from '../api/lastRunHooks';
import { useCanvasPreferencesActions, useShowLastRunValues } from '../store/canvasPreferencesStore';
import { CopyReferenceButton } from './CopyReferenceButton';
import { clsx } from 'clsx';
import { Braces, ChevronDown, ChevronRight, Search } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Tooltip } from '@/shared/components/ui/primitives';
import { surfaceClasses } from '@/config/surface';
import {
  KIND_COLORS,
  primaryKind,
  toPort,
  type OutputFieldDescriptor,
} from '../config/handleKinds';
import type { NodeData } from '../types';

export interface UpstreamNode {
  /** Instance id on the canvas. */
  id: string;
  /** The alias a reference uses — `{{nodes.<alias>.output.…}}`. */
  alias: string;
  /** Display name, for the group header. */
  label: string;
  /** Node type id, shown so two instances of one type are distinguishable. */
  nodeType: string;
  /** Declared fields across every non-error output. */
  fields: OutputFieldDescriptor[];
  /** True when the node declares no schema — offered, but with an explanation. */
  undeclared: boolean;
  /** Primary kind of the node's first output, for the group's colour dot. */
  kindColor: string;
  /**
   * How a field of this group is written. Absent for an upstream node, which is
   * `{{nodes.<alias>.output.<path>}}`; the run's subject supplies `{{subject.<path>}}`.
   */
  reference?: (path: string) => string;
}

/**
 * Walk the graph backwards from `nodeId` and collect what each reachable
 * ancestor can offer. Order is nearest-first: the node you just connected is
 * the one you most likely want to read from.
 */
export function collectUpstream(
  nodeId: string,
  nodes: { id: string; data: NodeData }[],
  edges: { source: string; target: string }[]
): UpstreamNode[] {
  const incoming = new Map<string, string[]>();
  for (const e of edges) {
    const list = incoming.get(e.target);
    if (list) list.push(e.source);
    else incoming.set(e.target, [e.source]);
  }
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const seen = new Set<string>([nodeId]);
  const ordered: string[] = [];
  let frontier = incoming.get(nodeId) ?? [];
  while (frontier.length > 0) {
    const next: string[] = [];
    for (const id of frontier) {
      if (seen.has(id)) continue;
      seen.add(id);
      ordered.push(id);
      next.push(...(incoming.get(id) ?? []));
    }
    frontier = next;
  }

  const out: UpstreamNode[] = [];
  for (const id of ordered) {
    const node = byId.get(id);
    if (!node) continue;
    const outputs = (node.data.config?.outputs ?? []).map((o) =>
      toPort(o as unknown as Parameters<typeof toPort>[0])
    );
    const usable = outputs.filter((o) => !o.kinds.includes('error'));
    // A node's handles share one output.json, so sibling handles often declare
    // the same fields — list each path once.
    const seen = new Set<string>();
    const fields = usable
      .flatMap((o) => o.outputSchema ?? [])
      .filter((f) => !seen.has(f.path) && (seen.add(f.path), true));
    // The alias a body reference uses is the node's alias when it has one, else
    // its instance id — the same resolution the import engine performs.
    const alias = (node.data as { alias?: string }).alias || node.data.label || id;
    out.push({
      id,
      alias,
      label: node.data.label || node.data.nodeId || id,
      nodeType: node.data.nodeId ?? '',
      fields,
      undeclared: fields.length === 0,
      kindColor: KIND_COLORS[usable.length > 0 ? primaryKind(usable[0]) : 'any'],
    });
  }
  return out;
}

export interface ReferencePickerProps {
  upstream: UpstreamNode[];
  /** Called with the full `{{nodes.alias.output.path}}` string. */
  onInsert: (reference: string) => void;
  onClose: () => void;
}

interface UpstreamFieldsProps {
  node: UpstreamNode;
  fields: OutputFieldDescriptor[];
  onInsert: (reference: string) => void;
  /** `path → short value` from the last run, when the reader asked for it. */
  samples?: Map<string, string> | null;
}

/** One upstream node's declared fields: click to insert, or copy. */
function UpstreamFields({ node, fields, onInsert, samples }: UpstreamFieldsProps) {
  const { t } = useI18n('workflows');
  return (
    <ul className="pl-4">
      {fields.map((f) => {
        const reference = node.reference
          ? node.reference(f.path)
          : nodeReference(node.alias, f.path);
        const sample = samples?.get(f.path);
        return (
          <li key={f.path} className="flex items-center gap-0.5">
            <Tooltip content={f.description}>
              <button
                type="button"
                onClick={() => onInsert(reference)}
                className="flex min-w-0 flex-1 items-baseline gap-1.5 rounded px-2 py-1 text-left hover:bg-[var(--surface-bg-hover)]"
              >
                <Braces className="h-3 w-3 flex-shrink-0 text-text-tertiary" />
                <code className="min-w-0 flex-1 truncate font-mono text-[10px] text-text">
                  {f.path}
                </code>
                {/* What the last run actually produced here — the declaration
                    says a field exists, this says what it looks like. */}
                {sample !== undefined && (
                  <span
                    className="max-w-[45%] truncate font-mono text-[9px] text-text-secondary"
                    title={t('CANVAS.REFERENCE_LAST_RUN_VALUE', { value: sample })}
                    data-testid="reference-last-value"
                  >
                    {sample}
                  </span>
                )}
                <span className="font-mono text-[9px] text-text-tertiary">{f.type}</span>
              </button>
            </Tooltip>
            {/* Copy, for pasting into a field this picker is not attached to. */}
            <CopyReferenceButton reference={reference} />
          </li>
        );
      })}
    </ul>
  );
}

/**
 * The same list, with each field's value from the pipeline's last run. Its own
 * component because it reads over the network: it is mounted only when the
 * reader has asked for last-run values, for a group that is open.
 */
function UpstreamFieldsWithLastRun({
  pipelineId,
  ...props
}: Omit<UpstreamFieldsProps, 'samples'> & { pipelineId: string }) {
  const { t } = useI18n('workflows');
  const { run } = useLastRun(pipelineId);
  const { samples, isLoading } = useLastRunSamples(pipelineId, run?.executionId, props.node.alias);
  return (
    <>
      <UpstreamFields {...props} samples={samples} />
      {/* Fields with no values and no reason read as a broken feature. */}
      {run && !isLoading && samples === null && (
        <p
          className="px-6 pb-1 text-[10px] leading-snug text-text-tertiary"
          data-testid="reference-last-run-no-output"
        >
          {t('CANVAS.REFERENCE_LAST_RUN_NO_OUTPUT')}
        </p>
      )}
    </>
  );
}

/** Which run the values come from, so they are never read as "current". */
function LastRunSource({ pipelineId }: { pipelineId: string }) {
  const { t } = useI18n('workflows');
  const { run, isLoading, isError } = useLastRun(pipelineId);
  const text = isLoading
    ? t('CANVAS.REFERENCE_LAST_RUN_LOADING')
    : isError
      ? t('CANVAS.REFERENCE_LAST_RUN_ERROR')
      : run
        ? t('CANVAS.REFERENCE_LAST_RUN_FROM', {
            time: run.startTime ? formatRelativeTime(run.startTime) : run.executionId,
            status: t(`PIPELINES.EXECUTIONS.STATUS.${run.status.toUpperCase()}`),
          })
        : t('CANVAS.REFERENCE_LAST_RUN_NONE');
  return (
    <p
      className="mb-1.5 px-0.5 text-[10px] leading-snug text-text-secondary"
      data-testid="reference-last-run-source"
    >
      {text}
    </p>
  );
}

export const ReferencePicker = memo(({ upstream, onInsert, onClose }: ReferencePickerProps) => {
  const { t } = useI18n('workflows');
  // Last-run values are offered only where there is a saved pipeline to read.
  const lastRunPipelineId = useLastRunPipelineId();
  const showLastRun = useShowLastRunValues();
  const { setShowLastRunValues } = useCanvasPreferencesActions();
  const [query, setQuery] = useState('');
  const [collapsed, setCollapsed] = useState<Set<string>>(() => new Set());

  const groups = useMemo(() => {
    const q = query.trim().toLowerCase();
    return upstream
      .map((node) => ({
        node,
        fields: q
          ? node.fields.filter(
              (f) => f.path.toLowerCase().includes(q) || f.description.toLowerCase().includes(q)
            )
          : node.fields,
      }))
      .filter((g) => (q ? g.fields.length > 0 : true));
  }, [upstream, query]);

  return (
    <div
      className={clsx(surfaceClasses('overlay', { rounded: 'lg' }), 'w-80 p-2 text-left shadow-xl')}
    >
      <div className="flex items-center justify-between gap-2 px-0.5 pb-1.5">
        <span className="text-[11px] font-medium text-text">{t('CANVAS.REFERENCE_PICKER')}</span>
        <button
          type="button"
          onClick={onClose}
          className="rounded px-1 text-[11px] text-text-secondary hover:text-text"
        >
          {t('CANVAS.CLOSE')}
        </button>
      </div>

      {upstream.length === 0 ? (
        <p className="px-1 pb-1 text-[11px] leading-snug text-text-secondary">
          {t('CANVAS.REFERENCE_NO_UPSTREAM')}
        </p>
      ) : (
        <>
          <div className="relative mb-1.5">
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder={t('CANVAS.REFERENCE_SEARCH')}
              aria-label={t('CANVAS.REFERENCE_SEARCH')}
              className="w-full rounded-md border border-[var(--surface-border)] bg-wf-input-bg px-2 py-1 pr-7 text-xs text-wf-text-primary outline-none focus:border-[var(--color-primary)]"
            />
            <Search className="pointer-events-none absolute right-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-text-secondary" />
          </div>
          {lastRunPipelineId && (
            <label className="mb-1.5 flex cursor-pointer items-center gap-1.5 px-0.5 text-[11px] text-text-secondary">
              <input
                type="checkbox"
                checked={showLastRun}
                onChange={(event) => setShowLastRunValues(event.target.checked)}
                className="h-3 w-3 accent-[var(--color-primary)]"
                data-testid="reference-last-run-toggle"
              />
              {t('CANVAS.REFERENCE_LAST_RUN_TOGGLE')}
            </label>
          )}
          {lastRunPipelineId && showLastRun && <LastRunSource pipelineId={lastRunPipelineId} />}
          <div className="max-h-72 overflow-y-auto">
            {groups.map(({ node, fields }) => {
              const isCollapsed = collapsed.has(node.id);
              const Chevron = isCollapsed ? ChevronRight : ChevronDown;
              return (
                <div key={node.id} className="mb-1">
                  <button
                    type="button"
                    onClick={() =>
                      setCollapsed((prev) => {
                        const next = new Set(prev);
                        if (next.has(node.id)) next.delete(node.id);
                        else next.add(node.id);
                        return next;
                      })
                    }
                    className="flex w-full items-center gap-1.5 rounded px-1 py-1 text-left hover:bg-[var(--surface-bg-hover)]"
                  >
                    <Chevron className="h-3 w-3 flex-shrink-0 text-text-secondary" />
                    <span
                      aria-hidden
                      className="h-2 w-2 flex-shrink-0 rounded-full"
                      style={{ backgroundColor: node.kindColor }}
                    />
                    <span className="min-w-0 flex-1 truncate text-[11px] font-medium text-text">
                      {node.label}
                    </span>
                    <span className="font-mono text-[9px] text-text-tertiary">
                      {node.fields.length || ''}
                    </span>
                  </button>
                  {!isCollapsed &&
                    (node.undeclared ? (
                      <p className="px-6 pb-1 text-[10px] leading-snug text-text-tertiary">
                        {t('CANVAS.REFERENCE_UNDECLARED')}
                      </p>
                    ) : lastRunPipelineId && showLastRun && !node.reference ? (
                      // A step's own output is only read for a group that is open,
                      // so the cost follows what the reader is looking at. The run's
                      // subject (a custom `reference`) is not a step and has none.
                      <UpstreamFieldsWithLastRun
                        pipelineId={lastRunPipelineId}
                        node={node}
                        fields={fields}
                        onInsert={onInsert}
                      />
                    ) : (
                      <UpstreamFields node={node} fields={fields} onInsert={onInsert} />
                    ))}
                </div>
              );
            })}
          </div>
        </>
      )}
    </div>
  );
});
ReferencePicker.displayName = 'ReferencePicker';

/**
 * "Insert a reference" — the button and popover every reference-capable field
 * shares. What insertion MEANS is the field's business (`onInsert`): a text field
 * appends, a JSON field inserts at the caret. Renders nothing when the node has
 * nothing upstream to read.
 */
export function ReferenceControl({
  upstream,
  onInsert,
  label,
}: {
  upstream: UpstreamNode[] | undefined;
  onInsert: (reference: string) => void;
  label: string;
}) {
  const [open, setOpen] = useState(false);
  if (!upstream || upstream.length === 0) return null;
  return (
    <div className="relative">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="rounded px-1 py-0.5 text-[10px] text-text-secondary hover:bg-[var(--surface-bg-hover)] hover:text-text"
        aria-expanded={open}
      >
        {label}
      </button>
      {open && (
        <div className="absolute right-0 top-6 z-floating">
          <ReferencePicker
            upstream={upstream}
            onInsert={(reference) => {
              onInsert(reference);
              setOpen(false);
            }}
            onClose={() => setOpen(false)}
          />
        </div>
      )}
    </div>
  );
}
