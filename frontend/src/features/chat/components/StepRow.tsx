/**
 * StepRow: one step of an agent turn, as one line.
 *
 * Pure view with no runtime hooks, so the turn summary in the thread and the panel's
 * Activity tab draw a step the same way. `children` is the "Details" content (arguments,
 * result), shown behind a disclosure.
 */
import type { ReactNode } from 'react';
import { ArrowRight, Check, CircleAlert, Hand, Loader2 } from 'lucide-react';
import { clsx } from 'clsx';

import { useI18n } from '@/i18n';

export interface StepRowProps {
  label: string;
  /** One key argument, e.g. the search text. */
  detail?: string;
  /** `waiting` means the step needs the person. */
  status: 'running' | 'done' | 'failed' | 'waiting';
  durationMs?: number;
  resultCount?: number;
  onOpenResults?: () => void;
  children?: ReactNode;
}

function seconds(ms: number): string {
  return ms < 950 ? `${Math.max(1, Math.round(ms))} ms` : `${(ms / 1000).toFixed(1)} s`;
}

export function StepRow({
  label,
  detail,
  status,
  durationMs,
  resultCount,
  onOpenResults,
  children,
}: StepRowProps) {
  const { t } = useI18n(['chat']);
  const statusWord =
    status === 'running'
      ? t('chat:STEP.RUNNING', { defaultValue: 'Running' })
      : status === 'failed'
        ? t('chat:STEP.FAILED', { defaultValue: 'Failed' })
        : status === 'waiting'
          ? t('chat:STEP.WAITING', { defaultValue: 'Needs your input' })
          : t('chat:STEP.DONE', { defaultValue: 'Done' });
  const Icon =
    status === 'running'
      ? Loader2
      : status === 'failed'
        ? CircleAlert
        : status === 'waiting'
          ? Hand
          : Check;
  return (
    <div data-step-status={status} className="py-1 text-[13px] text-[var(--color-text-secondary)]">
      <div className="flex min-w-0 items-center gap-2">
        <Icon
          aria-hidden="true"
          className={clsx(
            'h-3.5 w-3.5 shrink-0',
            status === 'running' && 'text-[var(--color-primary)] motion-safe:animate-spin',
            status === 'failed' && 'text-[var(--color-danger)]',
            status === 'waiting' && 'text-[var(--color-primary)]',
            status === 'done' && 'text-[var(--color-text-tertiary)]'
          )}
        />
        <span className="sr-only">{statusWord}</span>
        <span className="shrink-0 font-medium text-[var(--color-text)]">{label}</span>
        {detail ? (
          <span className="min-w-0 truncate text-[var(--color-text-tertiary)]">{detail}</span>
        ) : null}
        {durationMs !== undefined ? (
          <span className="ml-auto shrink-0 text-xs text-[var(--color-text-tertiary)]">
            {seconds(durationMs)}
          </span>
        ) : null}
        {onOpenResults ? (
          <button
            type="button"
            onClick={onOpenResults}
            className={clsx(
              'inline-flex shrink-0 items-center gap-0.5 rounded px-1 text-xs text-[var(--color-primary)] hover:underline',
              durationMs === undefined && 'ml-auto'
            )}
          >
            {resultCount !== undefined
              ? t('chat:STEP.RESULTS', { count: resultCount, defaultValue: '{{count}} results' })
              : t('chat:STEP.OPEN_RESULTS', { defaultValue: 'Results' })}
            <ArrowRight aria-hidden="true" className="h-3 w-3" />
          </button>
        ) : null}
      </div>
      {children ? (
        <details className="mt-1 pl-5 text-xs">
          <summary className="cursor-pointer text-[var(--color-text-tertiary)]">
            {t('chat:STEP.DETAILS', { defaultValue: 'Details' })}
          </summary>
          <div className="mt-1">{children}</div>
        </details>
      ) : null}
    </div>
  );
}
