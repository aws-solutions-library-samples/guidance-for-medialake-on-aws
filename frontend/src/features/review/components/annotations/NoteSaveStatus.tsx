/**
 * NoteSaveStatus — the visible result of a note auto-save ("Saving…", "Saved", or a
 * failure with Retry). Announced politely so screen-reader users hear it too.
 */

import { AlertTriangle, Check } from 'lucide-react';
import { Button } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import type { NoteSaveState } from '../../hooks/useNoteAutosave';

export function NoteSaveStatus({ state, onRetry }: { state: NoteSaveState; onRetry: () => void }) {
  const { t } = useI18n(['review', 'common']);
  return (
    <div
      className="min-h-5 text-xs"
      role="status"
      aria-live="polite"
      data-testid="note-save-status"
    >
      {state === 'saving' && (
        <span className="text-text-secondary">{t('WORKSPACE.ANNOTATIONS.SAVING')}</span>
      )}
      {state === 'saved' && (
        <span className="inline-flex items-center gap-1 text-text-secondary">
          <Check size={12} aria-hidden="true" />
          {t('WORKSPACE.ANNOTATIONS.SAVED')}
        </span>
      )}
      {state === 'error' && (
        <span className="inline-flex items-center gap-2 text-danger">
          <AlertTriangle size={12} aria-hidden="true" />
          {t('WORKSPACE.ANNOTATIONS.SAVE_FAILED')}
          <Button variant="ghost" size="sm" onPress={onRetry}>
            {t('common:ACTIONS.RETRY')}
          </Button>
        </span>
      )}
    </div>
  );
}
