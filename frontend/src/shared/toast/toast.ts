/**
 * Shared toast API — the ONE stable, org-standard toast surface.
 *
 * Backed by React Aria's ToastQueue (accessibility, timeout + pause-on-hover,
 * max-visible cap, SR announcements) and rendered by ToastCard. App code imports
 * `toast` from `@/shared/toast` and never touches React Aria or a vendor
 * directly. This layer:
 *  - exposes the spec contract: success/error/info/warning/loading/promise/
 *    custom/dismiss/update;
 *  - applies policy defaults (per-severity duration, error/loading persistent +
 *    close button) from ./policy;
 *  - dedupes identical (severity+message) toasts within a short window;
 *  - emits telemetry for shown/action/dismissed/timed_out.
 *
 * Signature convention: `toast.success(message, options?)`.
 */

import type { ReactNode } from 'react';
import {
  DEDUPE_WINDOW_MS,
  resolveDuration,
  shouldShowClose,
  SHOW_LIFETIME_PROGRESS_DEFAULT,
  type ToastSeverity,
} from './policy';
import { emitToastEvent } from './telemetry';
import { enqueue, dequeue } from './queue';
import type { ToastAction, ToastContent } from './types';

/** Options accepted by the shared toast helpers. */
export interface ToastOptions {
  /** Secondary body text. Keep concise for accessibility. */
  description?: ReactNode;
  /** Auto-dismiss timing (ms). Omit to use the policy default for the severity. */
  duration?: number;
  /** Force manual dismissal (overrides duration → persistent). */
  persistent?: boolean;
  /** Force-show (or hide) the close button. Defaults per policy. */
  closable?: boolean;
  /** Stable id for update/dedupe/replace (loading → success/error flows). */
  id?: string | number;
  /** Primary call-to-action button. */
  action?: ToastAction;
  /** Bypass the dedupe window for this call. */
  allowDuplicate?: boolean;
  /** Show a lifetime-progress bar that depletes over the timeout. */
  showLifetimeProgress?: boolean;
  /** Determinate task-progress percent [0..100] (uploads/imports). */
  progress?: number;
  /** Called when the toast closes (user or timeout). */
  onClose?: () => void;
}

/** Recent (severity+message) fingerprints for dedupe. */
const recent = new Map<string, number>();

function isDuplicate(severity: ToastSeverity, message: string, opts?: ToastOptions): boolean {
  if (opts?.allowDuplicate || opts?.id != null) return false;
  const key = `${severity}::${message}`;
  const now = Date.now();
  const last = recent.get(key);
  recent.set(key, now);
  if (recent.size > 100) {
    for (const [k, ts] of recent) if (now - ts > DEDUPE_WINDOW_MS) recent.delete(k);
  }
  return last != null && now - last < DEDUPE_WINDOW_MS;
}

function fireSeverity(
  severity: ToastSeverity,
  message: string,
  opts?: ToastOptions
): string | undefined {
  if (severity !== 'loading' && isDuplicate(severity, message, opts)) return undefined;

  const duration = resolveDuration(severity, {
    duration: opts?.duration,
    persistent: opts?.persistent,
  });
  const finite = Number.isFinite(duration);
  const closable = shouldShowClose(severity, {
    closable: opts?.closable,
    persistent: opts?.persistent,
    duration: opts?.duration,
  });

  const action: ToastAction | undefined = opts?.action
    ? {
        label: opts.action.label,
        onClick: (e) => {
          emitToastEvent('action_clicked', { severity, id: opts?.id, hasAction: true });
          opts.action!.onClick(e);
        },
      }
    : undefined;

  const content: ToastContent = {
    id: opts?.id,
    severity,
    title: message,
    description: opts?.description,
    action,
    closable,
    showLifetimeProgress: (opts?.showLifetimeProgress ?? SHOW_LIFETIME_PROGRESS_DEFAULT) && finite,
    lifetimeMs: finite ? duration : undefined,
    progress: opts?.progress,
  };

  emitToastEvent('shown', { severity, id: opts?.id, hasAction: Boolean(action) });

  const id = enqueue(content, {
    timeout: finite ? duration : undefined,
    onClose: () => {
      emitToastEvent('dismissed', { severity, id: opts?.id, hasAction: Boolean(action) });
      opts?.onClose?.();
    },
  });
  return id;
}

export interface PromiseMessages<T> {
  loading: string;
  success: string | ((data: T) => string);
  error: string | ((err: unknown) => string);
}

/**
 * The shared, standardized toast API. Import as:
 *   `import { toast } from '@/shared/toast';`
 *
 * Callable for a default (info) toast — `toast('Saved')` — with severity +
 * lifecycle methods attached, so the whole app depends only on this surface.
 */
function toastFn(message: string, opts?: ToastOptions): string | undefined {
  return fireSeverity('info', message, opts);
}

export const toast = Object.assign(toastFn, {
  success: (message: string, opts?: ToastOptions) => fireSeverity('success', message, opts),
  error: (message: string, opts?: ToastOptions) => fireSeverity('error', message, opts),
  warning: (message: string, opts?: ToastOptions) => fireSeverity('warning', message, opts),
  info: (message: string, opts?: ToastOptions) => fireSeverity('info', message, opts),
  /** Neutral message toast. */
  message: (message: string, opts?: ToastOptions) => fireSeverity('info', message, opts),

  /** Persistent loading toast (resolve via `promise`, `update`, or `dismiss`). */
  loading: (message: string, opts?: ToastOptions) =>
    fireSeverity('loading', message, { ...opts, persistent: true }),

  /**
   * Promise-driven toast: shows a loading toast, then updates the SAME toast to
   * success or error when the promise settles.
   */
  promise: <T>(promise: Promise<T>, messages: PromiseMessages<T>, opts?: ToastOptions) => {
    const id = opts?.id ?? `promise-${Math.random().toString(36).slice(2)}`;
    fireSeverity('loading', messages.loading, { ...opts, id, persistent: true });
    promise.then(
      (data) => {
        const msg =
          typeof messages.success === 'function' ? messages.success(data) : messages.success;
        fireSeverity('success', msg, { ...opts, id, allowDuplicate: true });
      },
      (err) => {
        const msg = typeof messages.error === 'function' ? messages.error(err) : messages.error;
        fireSeverity('error', msg, { ...opts, id, allowDuplicate: true });
      }
    );
    return promise;
  },

  /**
   * Custom-content toast. Renders arbitrary content via the `title` slot. The
   * escape hatch for the extended branch; prefer the typed helpers.
   */
  custom: (node: ReactNode, opts?: ToastOptions) => {
    const content: ToastContent = {
      id: opts?.id,
      severity: 'info',
      title: node,
      closable: shouldShowClose('info', opts),
    };
    const duration = resolveDuration('info', {
      duration: opts?.duration,
      persistent: opts?.persistent,
    });
    return enqueue(content, {
      timeout: Number.isFinite(duration) ? duration : undefined,
      onClose: opts?.onClose,
    });
  },

  /** Dismiss a specific toast by id, or all when omitted. */
  dismiss: (id?: string | number) => dequeue(id),

  /** Update/replace an existing toast by id (patch severity/message/options). */
  update: (
    id: string | number,
    patch: { severity?: Exclude<ToastSeverity, 'loading'>; message: string } & ToastOptions
  ) => {
    const { severity = 'info', message, ...opts } = patch;
    return fireSeverity(severity, message, { ...opts, id, allowDuplicate: true });
  },
});

export type SharedToast = typeof toast;
