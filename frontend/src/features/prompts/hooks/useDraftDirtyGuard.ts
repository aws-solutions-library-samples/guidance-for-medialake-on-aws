/**
 * useDraftDirtyGuard — navigation guard for unsaved prompt-draft edits.
 *
 * Mirrors the workflow canvas's `useDirtyGuard`: a `beforeunload` prompt for
 * tab close/reload plus the shared themed `confirm()` for in-app route
 * changes, both active only while the editor is dirty. Without it, the detail
 * page's Back button silently discarded every unsaved draft edit.
 *
 * The in-app guard uses the design-system `confirm()` (ConfirmHost), NOT
 * `window.confirm` — `shouldBlockFn` accepts a `Promise<boolean>`. Only the
 * `beforeunload` path stays browser-native, because browsers force their own
 * chrome there.
 *
 * The `shouldBlockFn` reads the dirty flag through a ref so a
 * `setDirty(false)` + `navigate()` sequence in one tick (e.g. right after a
 * successful save) sees the latest value rather than a stale closure.
 */

import { useEffect, useRef } from 'react';
import { useBlocker } from '@tanstack/react-router';
import { useI18n } from '@/i18n';
import { confirm } from '@/shared/components/feedback';

export function useDraftDirtyGuard(isDirty: boolean): void {
  const { t } = useI18n(['prompts', 'common']);
  const dirtyRef = useRef(isDirty);

  useEffect(() => {
    dirtyRef.current = isDirty;
  }, [isDirty]);

  useBlocker({
    shouldBlockFn: async () => {
      if (!dirtyRef.current) return false;
      const leave = await confirm({
        title: t('DIRTY_GUARD.TITLE'),
        message: t('DRAFT.UNSAVED_CHANGES_CONFIRM'),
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
