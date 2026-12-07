/**
 * ToastCard — the visual shell for a single toast, rendered inside the React
 * Aria ToastRegion. Provides icon, title, description, optional action button,
 * close control, and optional ToastProgress. Colors map to the SAME status
 * tokens the notification center uses so severity reads consistently.
 */

import {
  UNSTABLE_Toast as Toast,
  UNSTABLE_ToastContent as ToastContent,
  Button,
} from 'react-aria-components';
import { CheckCircle, XCircle, AlertTriangle, Info, Loader2, X } from 'lucide-react';
import { clsx } from 'clsx';
import type { ToastSeverity } from './policy';
import type { ToastContent as ToastPayload } from './types';
import { ToastProgress } from './ToastProgress';
import { useToastPaused } from './pausedContext';

const ICON: Record<ToastSeverity, React.ElementType> = {
  success: CheckCircle,
  error: XCircle,
  warning: AlertTriangle,
  info: Info,
  loading: Loader2,
};

const accentBorder: Record<ToastSeverity, string> = {
  success: 'border-l-[var(--dt-status-success-text)]',
  error: 'border-l-[var(--dt-status-error-text)]',
  warning: 'border-l-[var(--dt-status-warning-text)]',
  info: 'border-l-[var(--dt-status-info-text)]',
  loading: 'border-l-[var(--color-primary)]',
};

const iconColor: Record<ToastSeverity, string> = {
  success: 'text-[var(--dt-status-success-text)]',
  error: 'text-[var(--dt-status-error-text)]',
  warning: 'text-[var(--dt-status-warning-text)]',
  info: 'text-[var(--dt-status-info-text)]',
  loading: 'text-[var(--color-primary)]',
};

/** Structural shape of a queued toast (avoids importing react-stately types). */
export interface QueuedToastLike {
  key: string;
  content: ToastPayload;
}

export interface ToastCardProps {
  toast: QueuedToastLike;
  /** Region hover/focus — pauses the lifetime progress bar to match RAC timers. */
  paused?: boolean;
}

export function ToastCard({ toast, paused }: ToastCardProps) {
  const regionPaused = useToastPaused();
  const c = toast.content;
  const severity: ToastSeverity = c.severity;
  const Icon = ICON[severity];

  return (
    <Toast
      toast={toast}
      className={clsx(
        'group flex w-[360px] max-w-[calc(100vw-2rem)] gap-3 p-3 pr-2',
        'rounded-xl border border-l-4',
        'bg-[var(--surface-bg)] border-[var(--surface-border)]',
        'surface-backdrop surface-noise',
        'shadow-[0_4px_16px_var(--surface-shadow)]',
        'text-[var(--color-text)]',
        'data-[focus-visible]:outline-none data-[focus-visible]:ring-2 data-[focus-visible]:ring-[var(--color-primary)]',
        accentBorder[severity]
      )}
    >
      <div className="shrink-0 pt-0.5">
        <Icon
          className={clsx('h-5 w-5', iconColor[severity], severity === 'loading' && 'animate-spin')}
        />
      </div>

      <ToastContent className="flex min-w-0 flex-1 flex-col">
        {/* `overflow-wrap: anywhere`: a long unbroken name (a file name, an id) would
            otherwise run past the card's edge rather than wrap. */}
        <div className="text-sm font-medium text-[var(--color-text)] [overflow-wrap:anywhere] slot-[title]">
          {c.title}
        </div>
        {c.description && (
          <div className="mt-0.5 text-xs text-[var(--color-text-secondary)] [overflow-wrap:anywhere] slot-[description]">
            {c.description}
          </div>
        )}

        {(c.showLifetimeProgress || typeof c.progress === 'number') && (
          <ToastProgress
            severity={severity}
            progress={c.progress}
            lifetimeMs={c.showLifetimeProgress ? c.lifetimeMs : undefined}
            paused={paused ?? regionPaused}
          />
        )}

        {c.action && (
          <div className="mt-2">
            <Button
              onPress={(e) =>
                c.action!.onClick(e as unknown as React.MouseEvent<HTMLButtonElement>)
              }
              className="rounded-lg px-2.5 py-1 text-xs font-medium bg-[var(--color-primary)] text-[var(--color-text-on-primary)] hover:opacity-90 data-[focus-visible]:outline-none data-[focus-visible]:ring-2 data-[focus-visible]:ring-[var(--color-primary)]"
            >
              {c.action.label}
            </Button>
          </div>
        )}
      </ToastContent>

      {c.closable && (
        <Button
          slot="close"
          aria-label="Dismiss"
          className={clsx(
            'shrink-0 self-start rounded-lg p-1',
            'text-[var(--color-text-secondary)] hover:text-[var(--color-text)]',
            'hover:bg-[var(--surface-bg-hover)]',
            'data-[focus-visible]:outline-none data-[focus-visible]:ring-2 data-[focus-visible]:ring-[var(--color-primary)]'
          )}
        >
          <X className="h-4 w-4" />
        </Button>
      )}
    </Toast>
  );
}
