/**
 * Toast content model — the payload carried through the React Aria ToastQueue
 * and rendered by ToastCard. App code never constructs this directly; it comes
 * from the `toast.*` API.
 */

import type { ReactNode } from 'react';
import type { ToastSeverity } from './policy';

/** A primary call-to-action rendered as a button inside the toast. */
export interface ToastAction {
  label: ReactNode;
  onClick: (e: React.MouseEvent<HTMLButtonElement>) => void;
}

/** The content of one toast in the queue. */
export interface ToastContent {
  /** Stable id (dedupe/update/replace). Mirrors the ToastQueue key. */
  id?: string | number;
  severity: ToastSeverity;
  title: ReactNode;
  description?: ReactNode;
  action?: ToastAction;
  /** Whether a close button should render. */
  closable: boolean;
  /**
   * Lifetime-progress bar: show a bar that depletes over the toast's timeout.
   * Ignored when the toast is persistent (no finite timeout).
   */
  showLifetimeProgress?: boolean;
  /** Effective timeout in ms (finite) used to drive the lifetime bar. */
  lifetimeMs?: number;
  /**
   * Task-progress percent [0..100] for uploads/imports. When present, renders a
   * determinate task bar instead of (or in addition to) the lifetime bar.
   */
  progress?: number;
}
