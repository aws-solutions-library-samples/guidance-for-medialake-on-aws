/**
 * Data Grid — empty / loading state renderers.
 */

import { AlertCircle } from 'lucide-react';
import { Button, Spinner } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';

export function DataGridEmpty() {
  const { t } = useI18n('data-grid');
  return (
    <div role="status" className="py-10 text-center text-sm text-text-secondary">
      {t('STATE.EMPTY')}
    </div>
  );
}

export function DataGridLoading() {
  const { t } = useI18n('data-grid');
  // The Spinner primitive already exposes role="status"; the wrapper must not add a second.
  return (
    <div className="flex items-center justify-center gap-2 py-10 text-sm text-text-secondary">
      <Spinner size="sm" />
      <span>{t('STATE.LOADING')}</span>
    </div>
  );
}

/** Initial-load error state (server mode), with an optional retry. */
export function DataGridError({ onRetry }: { onRetry?: () => void }) {
  const { t } = useI18n(['data-grid', 'common']);
  return (
    <div
      role="alert"
      className="flex flex-col items-center justify-center gap-3 py-10 text-sm text-text-secondary"
    >
      <AlertCircle className="w-6 h-6 text-status-error-text" aria-hidden="true" />
      <span>{t('STATE.LOAD_ERROR')}</span>
      {onRetry && (
        <Button variant="secondary" size="sm" onPress={onRetry}>
          {t('common:ACTIONS.RETRY')}
        </Button>
      )}
    </div>
  );
}
