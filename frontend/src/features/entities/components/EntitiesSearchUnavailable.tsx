/**
 * Inline notice for `503 SEARCH_UNAVAILABLE` on the entities list.
 *
 * An unanswerable search index is not "no entities", so the list says so and offers
 * Retry. It renders beside the toolbar rather than replacing the page, which keeps the
 * filters, view controls and Trash link usable. Any other error (or none) renders nothing.
 */

import { useI18n } from '@/i18n';
import { Button } from '@/shared/components/ui/primitives';
import { isSearchUnavailable } from '../api/lifecycle';

export function EntitiesSearchUnavailable({
  error,
  onRetry,
}: {
  error: unknown;
  onRetry: () => void;
}) {
  const { t } = useI18n(['entities', 'common']);
  if (!isSearchUnavailable(error)) return null;
  return (
    <div
      className="flex items-center justify-between gap-3 rounded-lg border border-[var(--surface-border)] px-3 py-2 text-sm text-text-secondary"
      role="alert"
      data-testid="entities-search-unavailable"
    >
      <span>{t('SEARCH_UNAVAILABLE')}</span>
      <Button variant="ghost" size="sm" onPress={onRetry}>
        {t('common:ACTIONS.RETRY')}
      </Button>
    </div>
  );
}
