/**
 * Downloads UI state: the restore decision the dialog is open for.
 *
 * Not persisted, and nothing else lives here: the server is the record of a user's
 * downloads (`GET downloads`), which the Bin panel's Activity side and the profile
 * page's history both read.
 */

import { create } from 'zustand';
import type { DownloadItem, DownloadJob, RestoreOptions } from '../types';
import type { DownloadOptions } from '../hooks/useDownloads';

/**
 * What the restore dialog decides about.
 *
 * * `selection`: a download the user just asked for. Nothing exists on the server yet;
 *   confirming resends the same request with the chosen tier, cancelling leaves nothing.
 * * `job`: a job already waiting in `restore_required` (created before restores were
 *   confirmed up front); confirming calls `POST downloads/{id}/restore`.
 */
export type RestorePrompt = (
  | {
      kind: 'selection';
      items: DownloadItem[];
      options: DownloadOptions;
      restore: RestoreOptions;
      archivedCount: number;
    }
  | { kind: 'job'; job: DownloadJob }
) & {
  /**
   * Where focus goes back to when the dialog closes: the control that asked for the
   * download. The dialog is opened from state after an API round trip, not by a
   * trigger React Aria knows about, so its own focus restore landed on <body>.
   */
  returnFocus?: HTMLElement | null;
};

interface DownloadsState {
  restorePrompt: RestorePrompt | null;
  actions: {
    promptRestore: (prompt: RestorePrompt) => void;
    closeRestorePrompt: () => void;
    reset: () => void;
  };
}

const initial = { restorePrompt: null };

const useDownloadsStore = create<DownloadsState>()((set) => ({
  ...initial,
  actions: {
    promptRestore: (prompt) => set({ restorePrompt: prompt }),
    closeRestorePrompt: () => set({ restorePrompt: null }),
    reset: () => set(initial),
  },
}));

export const useRestorePrompt = () => useDownloadsStore((s) => s.restorePrompt);
export const useDownloadsActions = () => useDownloadsStore((s) => s.actions);
/** Imperative access for non-React callers (tests). */
export const downloadsStore = {
  getState: () => useDownloadsStore.getState(),
  actions: () => useDownloadsStore.getState().actions,
};
