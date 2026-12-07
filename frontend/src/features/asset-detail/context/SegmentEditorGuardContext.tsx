import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { useBlocker } from '@tanstack/react-router';
import { useI18n } from '@/i18n';
import { confirm } from '@/shared/components/feedback';

interface SegmentEditorGuardValue {
  isDirty: boolean;
  setDirty: (dirty: boolean) => void;
  requestTransition: (transition: () => void) => Promise<boolean>;
}

const passThroughGuard: SegmentEditorGuardValue = {
  isDirty: false,
  setDirty: () => undefined,
  requestTransition: async (transition) => {
    transition();
    return true;
  },
};

const SegmentEditorGuardContext = createContext<SegmentEditorGuardValue>(passThroughGuard);

export function SegmentEditorGuardProvider({ children }: { children: ReactNode }) {
  const { t } = useI18n(['assets']);
  const [isDirty, setDirtyState] = useState(false);
  const dirtyRef = useRef(false);

  const setDirty = useCallback((dirty: boolean) => {
    dirtyRef.current = dirty;
    setDirtyState(dirty);
  }, []);

  const confirmDiscard = useCallback(async () => {
    if (!dirtyRef.current) return true;
    return confirm({
      title: t('DETAIL.SHELL.SEGMENTS.EDIT_DIRTY_TITLE'),
      message: t('DETAIL.SHELL.SEGMENTS.EDIT_DIRTY_MESSAGE'),
      confirmLabel: t('DETAIL.SHELL.SEGMENTS.EDIT_DIRTY_DISCARD'),
      cancelLabel: t('DETAIL.SHELL.SEGMENTS.EDIT_DIRTY_STAY'),
      tone: 'danger',
    });
  }, [t]);

  const requestTransition = useCallback(
    async (transition: () => void) => {
      const proceed = await confirmDiscard();
      if (!proceed) return false;
      setDirty(false);
      transition();
      return true;
    },
    [confirmDiscard, setDirty]
  );

  useBlocker({
    shouldBlockFn: async () => {
      const proceed = await confirmDiscard();
      if (proceed) setDirty(false);
      return !proceed;
    },
    enableBeforeUnload: () => isDirty,
    disabled: false,
  });

  useEffect(
    () => () => {
      dirtyRef.current = false;
    },
    []
  );

  const value = useMemo(
    () => ({ isDirty, setDirty, requestTransition }),
    [isDirty, requestTransition, setDirty]
  );

  return (
    <SegmentEditorGuardContext.Provider value={value}>
      {children}
    </SegmentEditorGuardContext.Provider>
  );
}

export function useSegmentEditorGuard(): SegmentEditorGuardValue {
  return useContext(SegmentEditorGuardContext);
}
