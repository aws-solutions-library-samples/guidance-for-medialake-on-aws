/**
 * useDirtyGuard — Navigation guard for unsaved canvas changes.
 *
 * Prevents accidental data loss by:
 * 1. Triggering a browser `beforeunload` confirmation when closing/reloading the tab
 * 2. Showing the shared themed `confirm()` dialog when navigating to a
 *    different route via TanStack Router
 *
 * Both guards are active only when the workflow store reports `isDirty === true`.
 *
 * The in-app guard uses the design-system `confirm()` (ConfirmHost), NOT
 * `window.confirm`: `shouldBlockFn` accepts a `Promise<boolean>`, so the
 * themed, accessible, i18n'd dialog works for SPA route changes. Only the
 * `beforeunload` path stays browser-native — browsers force their own chrome
 * there and ignore custom messages, which is a platform constraint, not a
 * reason to give the in-app path the same unstyled treatment.
 *
 * The `shouldBlockFn` reads `isDirty` non-reactively via `getState()` so that
 * a programmatic `markSaved()` + `navigate()` sequence (e.g., after a
 * successful save) isn't blocked by a stale closure value — React hasn't
 * flushed the re-render between the two calls, but `getState()` sees the
 * latest value.
 */

import { useBlocker } from '@tanstack/react-router';
import { useI18n } from '@/i18n';
import { confirm } from '@/shared/components/feedback';
import { useIsDirty, useWorkflowStore } from '../store';

export function useDirtyGuard(): void {
  const { t } = useI18n('common');
  // Reactive read for `enableBeforeUnload` so browser close/reload guard
  // activates/deactivates as the dirty flag changes.
  const isDirty = useIsDirty();

  useBlocker({
    shouldBlockFn: async () => {
      // Non-reactive read so a markSaved() + navigate() sequence in the
      // same tick sees the latest value, not the stale closure.
      if (!useWorkflowStore.getState().isDirty) return false;

      const leave = await confirm({
        title: t('DIRTY_GUARD.TITLE'),
        message: t('DIRTY_GUARD.MESSAGE'),
        confirmLabel: t('DIRTY_GUARD.LEAVE'),
        cancelLabel: t('DIRTY_GUARD.STAY'),
        tone: 'danger',
      });
      return !leave;
    },
    enableBeforeUnload: () => isDirty,
    disabled: false,
  });
}
