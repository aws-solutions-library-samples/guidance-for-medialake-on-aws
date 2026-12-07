/**
 * ExecutionErrorMessage — render an SFN failure cause in the order it is read.
 *
 * The cause for a Lambda task failure is the serialized Lambda error payload, so
 * rendering it verbatim put a sentence, a class name, a request id and an escaped
 * stack trace on one unreadable line. This component ranks those instead:
 *
 *   1. the sentence, as prose — the only part most readers ever need;
 *   2. the request id, because it is the handle for a CloudWatch search;
 *   3. the stack trace, collapsed and as plain text — the form a stack is meant
 *      to be read in, not a JSON array of strings;
 *   4. the full payload, collapsed, through the same Monaco viewer the step
 *      inspector uses for outputs — the copy-into-a-ticket path, and the only
 *      thing that shows fields this component does not know about.
 *
 * Both disclosures are collapsed because neither answers the first question. The
 * stack trace in particular usually points at the middleware frame that re-raised
 * a contract error rather than at the node's own code, so leading with it would
 * bury the message behind machinery the reader did not ask about — but it is kept,
 * because when the failure *is* in node code it is the only thing that localizes
 * it.
 *
 * Shared by the execution-level panel and the per-step summary so a failure reads
 * identically wherever it surfaces.
 */

import { useState, type ReactNode } from 'react';
import { ChevronDown, ChevronRight, Copy } from 'lucide-react';
import { useI18n } from '@/i18n';
import { CodeEditor } from '@/shared/components/editor';
import { toast } from '@/shared/toast';
import { logger } from '@/utils/logger';
import { parseExecutionError, type OutcomeRow } from './executionErrorModel';

export interface ExecutionErrorMessageProps {
  /** The raw `cause` string as stored on the execution or step. */
  raw: string;
  /**
   * The error type the caller already renders next to this block. Used only to
   * suppress a duplicate: the parsed type is shown here just when it differs,
   * which is exactly the `States.TaskFailed` → `NodePermanentError` case where
   * the useful name is the one buried in the payload.
   */
  outerErrorType?: string;
}

/** Editor line height ≈18px + chrome, capped — mirrors DocumentRenderer. */
function editorHeight(text: string): number {
  return Math.min(384, Math.max(96, text.split('\n').length * 18 + 16));
}

export function ExecutionErrorMessage({ raw, outerErrorType }: ExecutionErrorMessageProps) {
  const { t } = useI18n('workflows');
  const [stackOpen, setStackOpen] = useState(false);
  const [payloadOpen, setPayloadOpen] = useState(false);

  const parsed = parseExecutionError(raw);
  const headline = parsed.message ?? parsed.raw;
  const showParsedType =
    parsed.errorType !== undefined && parsed.errorType !== outerErrorType ? parsed.errorType : null;

  const copy = async (text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      toast.success(t('PIPELINES.EXECUTIONS.DETAIL.ERROR_COPIED'));
    } catch (error) {
      logger.error('[ExecutionErrorMessage] clipboard write failed', { error });
      toast.error(t('PIPELINES.EXECUTIONS.DETAIL.ERROR_COPY_FAILED'));
    }
  };

  return (
    <div className="space-y-2" data-testid="execution-error-message">
      {/* The sentence. Still a <pre> so a cause that carries its own line breaks
          keeps them, but wrapping and unclamped so it is never truncated. */}
      <pre
        className="max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-md bg-[var(--surface-bg)] p-2 font-mono text-xs text-text"
        data-testid="error-headline"
      >
        {headline}
      </pre>

      {(showParsedType || parsed.requestId) && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-text-secondary">
          {showParsedType && (
            <span data-testid="error-underlying-type">
              {t('PIPELINES.EXECUTIONS.DETAIL.ERROR_UNDERLYING_TYPE')}{' '}
              <span className="font-mono text-text">{showParsedType}</span>
            </span>
          )}
          {parsed.requestId && (
            <span className="inline-flex items-center gap-1" data-testid="error-request-id">
              {t('PIPELINES.EXECUTIONS.DETAIL.ERROR_REQUEST_ID')}{' '}
              <span className="font-mono text-text">{parsed.requestId}</span>
              <CopyButton
                onCopy={() => copy(parsed.requestId!)}
                label={t('PIPELINES.EXECUTIONS.DETAIL.ERROR_COPY_REQUEST_ID')}
              />
            </span>
          )}
        </div>
      )}

      {parsed.outcomeTable && <OutcomeTable rows={parsed.outcomeTable} />}

      {parsed.stackFrames.length > 0 && (
        <Disclosure
          open={stackOpen}
          onToggle={() => setStackOpen((v) => !v)}
          label={
            stackOpen
              ? t('PIPELINES.EXECUTIONS.DETAIL.ERROR_STACK_HIDE')
              : t('PIPELINES.EXECUTIONS.DETAIL.ERROR_STACK_SHOW', {
                  count: parsed.stackFrames.length,
                })
          }
          testId="error-stack-toggle"
        >
          <pre
            className="max-h-64 overflow-auto whitespace-pre rounded-md bg-[var(--surface-bg)] p-2 font-mono text-xs text-text-secondary"
            data-testid="error-stack"
          >
            {parsed.stackFrames.join('\n')}
          </pre>
        </Disclosure>
      )}

      {parsed.payload && (
        <Disclosure
          open={payloadOpen}
          onToggle={() => setPayloadOpen((v) => !v)}
          label={
            payloadOpen
              ? t('PIPELINES.EXECUTIONS.DETAIL.ERROR_PAYLOAD_HIDE')
              : t('PIPELINES.EXECUTIONS.DETAIL.ERROR_PAYLOAD_SHOW')
          }
          testId="error-payload-toggle"
          action={
            <CopyButton
              onCopy={() => copy(parsed.payload!)}
              label={t('PIPELINES.EXECUTIONS.DETAIL.ERROR_COPY_PAYLOAD')}
            />
          }
        >
          {/* Mounted only while open: Monaco measures its container, and a
              hidden container measures zero — a display:none disclosure would
              render a collapsed, unusable editor on first expand. */}
          <div data-testid="error-payload">
            <CodeEditor
              value={parsed.payload}
              language="json"
              readOnly
              height={editorHeight(parsed.payload)}
              ariaLabel={t('PIPELINES.EXECUTIONS.DETAIL.ERROR_PAYLOAD_LABEL')}
            />
          </div>
        </Disclosure>
      )}
    </div>
  );
}

// Internals

/** Rows shown before the rest are summarised; the full table is in the payload. */
export const OUTCOME_TABLE_VISIBLE_ROWS = 100;

/** Which operations succeeded and which did not, one row each. */
function OutcomeTable({ rows }: { rows: OutcomeRow[] }) {
  const { t } = useI18n('workflows');
  const shown = rows.slice(0, OUTCOME_TABLE_VISIBLE_ROWS);
  const hidden = rows.length - shown.length;
  const columns = [
    ['ref', 'OUTCOME_COLUMN_REF'],
    ['operation', 'OUTCOME_COLUMN_OPERATION'],
    ['entity', 'OUTCOME_COLUMN_ENTITY'],
    ['status', 'OUTCOME_COLUMN_STATUS'],
    ['code', 'OUTCOME_COLUMN_CODE'],
    ['cause', 'OUTCOME_COLUMN_CAUSE'],
  ] as const;
  return (
    <div className="space-y-1" data-testid="outcome-table">
      <p className="text-xs font-medium text-text-secondary">
        {t('PIPELINES.EXECUTIONS.DETAIL.OUTCOME_TABLE_TITLE', { count: rows.length })}
      </p>
      <div className="max-h-72 overflow-auto rounded-md border border-border">
        <table className="w-full text-left text-xs">
          <thead className="sticky top-0 bg-[var(--surface-bg)] text-text-secondary">
            <tr>
              {columns.map(([field, key]) => (
                <th key={field} scope="col" className="px-2 py-1 font-medium">
                  {t(`PIPELINES.EXECUTIONS.DETAIL.${key}`)}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {shown.map((row, index) => (
              <tr
                key={`${row.ref}-${index}`}
                className="border-t border-border align-top"
                data-testid="outcome-row"
                data-status={row.status}
              >
                {columns.map(([field]) => (
                  <td
                    key={field}
                    className={
                      field === 'cause'
                        ? 'whitespace-pre-wrap break-words px-2 py-1'
                        : 'px-2 py-1 font-mono'
                    }
                  >
                    {row[field] || <span aria-hidden="true">{'\u2014'}</span>}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {hidden > 0 && (
        <p className="text-xs text-text-secondary" data-testid="outcome-table-more">
          {t('PIPELINES.EXECUTIONS.DETAIL.OUTCOME_TABLE_MORE', { count: hidden })}
        </p>
      )}
    </div>
  );
}

/** Toggle + region, matching the step inspector's disclosure affordance. */
function Disclosure({
  open,
  onToggle,
  label,
  testId,
  action,
  children,
}: {
  open: boolean;
  onToggle: () => void;
  label: string;
  testId: string;
  action?: ReactNode;
  children: ReactNode;
}) {
  return (
    <div>
      <div className="flex items-center gap-2">
        <button
          type="button"
          onClick={onToggle}
          aria-expanded={open}
          className="inline-flex items-center gap-1 text-xs text-primary hover:underline"
          data-testid={testId}
        >
          {open ? (
            <ChevronDown size={13} aria-hidden="true" />
          ) : (
            <ChevronRight size={13} aria-hidden="true" />
          )}
          {label}
        </button>
        {open && action}
      </div>
      {open && <div className="mt-1">{children}</div>}
    </div>
  );
}

function CopyButton({ onCopy, label }: { onCopy: () => void; label: string }) {
  return (
    <button
      type="button"
      onClick={onCopy}
      aria-label={label}
      title={label}
      className="rounded p-0.5 text-text-tertiary transition-colors hover:bg-surface-bg-hover hover:text-text focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
    >
      <Copy size={12} aria-hidden="true" />
    </button>
  );
}
