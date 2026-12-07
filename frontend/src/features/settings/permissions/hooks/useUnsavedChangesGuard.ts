/**
 * Unsaved Changes Guard Hook
 *
 * Prevents accidental navigation away from dirty forms.
 * Handles both in-app navigation and browser beforeunload.
 */

import { useState, useCallback, useEffect } from 'react';

interface UseUnsavedChangesGuardOptions {
  isDirty: boolean;
  onConfirmNavigation?: () => void;
}

export function useUnsavedChangesGuard({
  isDirty,
  onConfirmNavigation,
}: UseUnsavedChangesGuardOptions) {
  const [pendingNavigation, setPendingNavigation] = useState<(() => void) | null>(null);
  const [isDialogOpen, setIsDialogOpen] = useState(false);

  // Browser beforeunload
  useEffect(() => {
    if (!isDirty) return;
    const handler = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = '';
    };
    window.addEventListener('beforeunload', handler);
    return () => window.removeEventListener('beforeunload', handler);
  }, [isDirty]);

  const requestNavigation = useCallback(
    (navigateFn: () => void) => {
      if (!isDirty) {
        navigateFn();
        return;
      }
      setPendingNavigation(() => navigateFn);
      setIsDialogOpen(true);
    },
    [isDirty]
  );

  const confirmNavigation = useCallback(() => {
    setIsDialogOpen(false);
    onConfirmNavigation?.();
    if (pendingNavigation) {
      pendingNavigation();
      setPendingNavigation(null);
    }
  }, [pendingNavigation, onConfirmNavigation]);

  const cancelNavigation = useCallback(() => {
    setIsDialogOpen(false);
    setPendingNavigation(null);
  }, []);

  return {
    isDialogOpen,
    requestNavigation,
    confirmNavigation,
    cancelNavigation,
  };
}
