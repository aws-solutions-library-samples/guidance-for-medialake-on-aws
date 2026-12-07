/**
 * confirmController — imperative `confirm()` / `prompt()` API.
 *
 * A themed, accessible, i18n-friendly replacement for `window.confirm` and
 * `window.prompt`. Mirrors the ergonomics of the `toast` helper: call it from
 * anywhere (including non-component async handlers) and await the result.
 *
 * Requires `<ConfirmHost />` to be mounted once at the app root.
 *
 * @example
 * const ok = await confirm({ message: t('CONFIRMATION.DELETE_MESSAGE'), tone: 'danger' });
 * if (!ok) return;
 *
 * @example
 * const name = await prompt({ title: t('PROMPT.RENAME_TITLE'), defaultValue: current });
 * if (name === null) return; // cancelled
 */

import type { ReactNode } from 'react';
import { enqueueDialog, type ConfirmTone } from './confirmStore';

let requestCounter = 0;

export interface ConfirmOptions {
  title?: ReactNode;
  message?: ReactNode;
  confirmLabel?: string;
  cancelLabel?: string;
  /** `danger` renders a destructive confirm button. Defaults to `default`. */
  tone?: ConfirmTone;
}

export interface PromptOptions {
  title?: ReactNode;
  message?: ReactNode;
  confirmLabel?: string;
  cancelLabel?: string;
  defaultValue?: string;
  placeholder?: string;
  /** `danger` renders a destructive confirm button, as for `confirm`. Defaults to `default`. */
  tone?: ConfirmTone;
}

/**
 * Show a themed confirmation dialog. Resolves `true` if the user confirms,
 * `false` if they cancel/dismiss.
 */
export function confirm(options: ConfirmOptions = {}): Promise<boolean> {
  return new Promise<boolean>((resolve) => {
    enqueueDialog({
      kind: 'confirm',
      id: ++requestCounter,
      title: options.title,
      message: options.message,
      confirmLabel: options.confirmLabel,
      cancelLabel: options.cancelLabel,
      tone: options.tone ?? 'default',
      resolve,
    });
  });
}

/**
 * Show a themed single-input prompt dialog. Resolves the entered string when
 * confirmed, or `null` when cancelled/dismissed.
 */
export function prompt(options: PromptOptions = {}): Promise<string | null> {
  return new Promise<string | null>((resolve) => {
    enqueueDialog({
      kind: 'prompt',
      id: ++requestCounter,
      title: options.title,
      message: options.message,
      confirmLabel: options.confirmLabel,
      cancelLabel: options.cancelLabel,
      defaultValue: options.defaultValue ?? '',
      placeholder: options.placeholder,
      tone: options.tone ?? 'default',
      resolve,
    });
  });
}
