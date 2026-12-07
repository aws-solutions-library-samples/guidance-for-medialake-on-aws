/**
 * SaveIndicator Component
 *
 * Shows save status in edit mode: "Saved ✓ / Saving… / Not saved — Retry"
 */

import { Check, Loader2, AlertCircle } from 'lucide-react';
import { useI18n } from '@/i18n';
import type { SaveStatus } from '../store/dashboardStore';

interface SaveIndicatorProps {
  status: SaveStatus;
  onRetry: () => void;
}

export function SaveIndicator({ status, onRetry }: SaveIndicatorProps) {
  const { t } = useI18n('dashboard');

  if (status === 'idle') return null;

  return (
    <span className="flex items-center gap-1.5 text-xs">
      {status === 'saved' && (
        <>
          <Check className="w-3 h-3 text-success" />
          <span className="text-success">{t('MANAGEMENT.STATUS_SAVED')}</span>
        </>
      )}
      {status === 'saving' && (
        <>
          <Loader2 className="w-3 h-3 text-text-secondary animate-spin" />
          <span className="text-text-secondary">{t('MANAGEMENT.STATUS_SAVING')}</span>
        </>
      )}
      {status === 'error' && (
        <>
          <AlertCircle className="w-3 h-3 text-danger" />
          <button onClick={onRetry} className="text-danger hover:underline">
            {t('MANAGEMENT.STATUS_ERROR_RETRY')}
          </button>
        </>
      )}
    </span>
  );
}
