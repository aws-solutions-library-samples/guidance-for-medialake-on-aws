/**
 * confirmStore — module-private Zustand store backing the imperative
 * confirm()/prompt() dialog API.
 *
 * The store is intentionally NOT exported from the package barrel. Consumers
 * interact with it only through the imperative `confirm`/`prompt` functions
 * (see `confirmController.ts`) and the `ConfirmHost` component, which reads it
 * via the exported selector + actions hooks.
 */

import { create } from 'zustand';
import type { ReactNode } from 'react';

// Types

export type ConfirmTone = 'default' | 'danger';

interface BaseRequest {
  /** Monotonic id, used as React key so each request remounts cleanly. */
  id: number;
  /** Pre-translated title. Falls back to an i18n default in the host. */
  title?: ReactNode;
  /** Pre-translated body message. Falls back to an i18n default in the host. */
  message?: ReactNode;
  /** Pre-translated confirm button label. Defaults to common ACTIONS.CONFIRM. */
  confirmLabel?: string;
  /** Pre-translated cancel button label. Defaults to common ACTIONS.CANCEL. */
  cancelLabel?: string;
  /** Visual tone of the confirm button. `danger` for destructive actions. */
  tone: ConfirmTone;
}

export interface ConfirmRequest extends BaseRequest {
  kind: 'confirm';
  resolve: (result: boolean) => void;
}

export interface PromptRequest extends BaseRequest {
  kind: 'prompt';
  defaultValue: string;
  placeholder?: string;
  resolve: (result: string | null) => void;
}

export type DialogRequest = ConfirmRequest | PromptRequest;

interface ConfirmStoreState {
  /** The dialog currently shown, or null when idle. */
  current: DialogRequest | null;
  /** Pending requests shown after `current` resolves (FIFO). */
  queue: DialogRequest[];
  enqueue: (request: DialogRequest) => void;
  resolveCurrent: (result: boolean | string | null) => void;
}

// Store (module-private — do not export)

const useConfirmStore = create<ConfirmStoreState>((set, get) => ({
  current: null,
  queue: [],
  enqueue: (request) =>
    set((state) =>
      state.current === null ? { current: request } : { queue: [...state.queue, request] }
    ),
  resolveCurrent: (result) => {
    const { current, queue } = get();
    if (!current) return;

    // Resolve the in-flight promise with the correctly-typed value.
    if (current.kind === 'prompt') {
      current.resolve(result as string | null);
    } else {
      current.resolve(Boolean(result));
    }

    // Advance the queue.
    const [next, ...rest] = queue;
    set({ current: next ?? null, queue: rest });
  },
}));

// Public access (selectors + actions only — never the raw store)

/** Reactive selector for the dialog the host should render. */
export const useConfirmCurrent = (): DialogRequest | null => useConfirmStore((s) => s.current);

/** Stable actions for the host to resolve the active dialog. */
export const useConfirmActions = (): {
  resolveCurrent: (result: boolean | string | null) => void;
} => {
  // Select the stable function reference directly. Returning a fresh object
  // from the selector would produce a new snapshot each render and trigger
  // an infinite useSyncExternalStore loop.
  const resolveCurrent = useConfirmStore((s) => s.resolveCurrent);
  return { resolveCurrent };
};

/** Imperative enqueue used by the controller (outside React). */
export const enqueueDialog = (request: DialogRequest): void =>
  useConfirmStore.getState().enqueue(request);
