/**
 * CallsRenderer — the outbound calls a step made, one row each.
 *
 * Renders the `calls` document the node middleware writes (`calls.json`,
 * schema `medialake.calls/1`): every Models Service call, `ctx.http` request and
 * AWS SDK call the handler made, with its request and response. Redaction and
 * size bounds are applied when it is written (see `call_recorder.py`), so this
 * view shows what is stored and adds nothing.
 *
 * Collapsed by default: a row answers "what was called, did it work, how long",
 * and opening it shows the request and the response. Anything that does not
 * look like a calls document falls back to the generic document view, so a
 * future schema change degrades to raw JSON rather than to nothing.
 */

import { useState } from 'react';
import { ChevronDown, ChevronRight } from 'lucide-react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { Badge } from '@/shared/components/ui/primitives';
import { CodeEditor } from '@/shared/components/editor';
import { DocumentRenderer } from './DocumentRenderer';
import { formatStructured } from './stepInspectorModel';
import type { StepDocument } from '../api/executions';

export interface RecordedCall {
  at?: string;
  kind: 'models' | 'http' | 'aws' | string;
  target: string;
  operation: string;
  status?: number | string | null;
  duration_ms?: number | null;
  request?: unknown;
  response?: unknown;
  error?: string;
}

interface CallsDocument {
  schema?: string;
  count?: number;
  omitted?: number;
  calls: RecordedCall[];
}

function asCallsDocument(inline: unknown): CallsDocument | null {
  if (!inline || typeof inline !== 'object') return null;
  const calls = (inline as { calls?: unknown }).calls;
  return Array.isArray(calls) ? (inline as CallsDocument) : null;
}

/** A call failed when it raised, or answered with a 4xx/5xx. */
export function callFailed(call: RecordedCall): boolean {
  if (call.error) return true;
  const status = typeof call.status === 'number' ? call.status : Number(call.status);
  return Number.isFinite(status) && status >= 400;
}

export function CallsRenderer({ document }: { document: StepDocument }) {
  const { t } = useI18n('workflows');
  const doc = asCallsDocument(document.inline);
  if (!doc) return <DocumentRenderer document={document} />;

  const failed = doc.calls.filter(callFailed).length;
  return (
    <div className="space-y-2" data-testid="calls-renderer">
      <p className="text-xs text-text-secondary">
        {t('PIPELINES.EXECUTIONS.DETAIL.CALLS.SUMMARY', {
          count: doc.count ?? doc.calls.length,
          failed,
        })}
      </p>
      <ul className="divide-y divide-border rounded-md border border-border">
        {doc.calls.map((call, i) => (
          <CallRow key={i} call={call} />
        ))}
      </ul>
      {!!doc.omitted && (
        <p className="text-[11px] text-text-tertiary" data-testid="calls-omitted">
          {t('PIPELINES.EXECUTIONS.DETAIL.CALLS.OMITTED', { count: doc.omitted })}
        </p>
      )}
      <p className="text-[11px] text-text-tertiary">
        {t('PIPELINES.EXECUTIONS.DETAIL.CALLS.REDACTION_NOTE')}
      </p>
    </div>
  );
}

const KNOWN_KINDS = new Set(['models', 'http', 'aws']);

function CallRow({ call }: { call: RecordedCall }) {
  const { t } = useI18n('workflows');
  const [open, setOpen] = useState(false);
  const bad = callFailed(call);
  const Chevron = open ? ChevronDown : ChevronRight;
  return (
    <li data-testid="call-row" data-failed={bad || undefined}>
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-center gap-2 px-2 py-1.5 text-left hover:bg-[var(--surface-bg-hover)]"
      >
        <Chevron className="h-3.5 w-3.5 flex-shrink-0 text-text-secondary" aria-hidden />
        <Badge variant="default">
          {KNOWN_KINDS.has(call.kind)
            ? t(`PIPELINES.EXECUTIONS.DETAIL.CALLS.KIND.${call.kind.toUpperCase()}`)
            : call.kind}
        </Badge>
        <span className="font-mono text-xs text-text">{call.operation}</span>
        <span
          className="min-w-0 flex-1 truncate font-mono text-[11px] text-text-secondary"
          title={call.target}
        >
          {call.target}
        </span>
        {call.status != null && (
          <span
            className={clsx(
              'font-mono text-[11px]',
              bad ? 'text-danger' : 'text-wf-status-success'
            )}
          >
            {call.status}
          </span>
        )}
        {bad && call.status == null && (
          <span className="font-mono text-[11px] text-danger">
            {t('PIPELINES.EXECUTIONS.DETAIL.CALLS.ERROR')}
          </span>
        )}
        {call.duration_ms != null && (
          <span className="w-16 text-right font-mono text-[11px] text-text-tertiary">
            {formatDuration(call.duration_ms)}
          </span>
        )}
      </button>
      {open && (
        <div className="space-y-2 px-2 pb-2" data-testid="call-detail">
          {call.error && (
            <p className="rounded-md border border-danger/40 bg-danger/10 px-2 py-1 font-mono text-[11px] text-danger">
              {call.error}
            </p>
          )}
          <Payload label={t('PIPELINES.EXECUTIONS.DETAIL.CALLS.REQUEST')} value={call.request} />
          <Payload label={t('PIPELINES.EXECUTIONS.DETAIL.CALLS.RESPONSE')} value={call.response} />
        </div>
      )}
    </li>
  );
}

function Payload({ label, value }: { label: string; value: unknown }) {
  const { t } = useI18n('workflows');
  if (value === undefined || value === null) {
    return (
      <div>
        <div className="text-[10px] font-medium uppercase tracking-wide text-text-tertiary">
          {label}
        </div>
        <p className="text-[11px] text-text-tertiary">
          {t('PIPELINES.EXECUTIONS.DETAIL.CALLS.EMPTY')}
        </p>
      </div>
    );
  }
  const text = formatStructured(value);
  const lines = text.split('\n').length;
  return (
    <div>
      <div className="mb-0.5 text-[10px] font-medium uppercase tracking-wide text-text-tertiary">
        {label}
      </div>
      <CodeEditor
        value={text}
        language="json"
        readOnly
        height={Math.min(320, Math.max(48, lines * 18 + 16))}
        ariaLabel={label}
      />
    </div>
  );
}

function formatDuration(ms: number): string {
  if (ms < 1000) return `${Math.round(ms)} ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)} s`;
  return `${Math.floor(ms / 60_000)}m ${Math.round((ms % 60_000) / 1000)}s`;
}
