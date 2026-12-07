/**
 * Data Grid — bulk-action bar.
 *
 * Appears above the table body when the current selection is non-empty, showing
 * the selected count, the consumer-supplied bulk actions, and a clear-selection
 * control. An action is disabled when the selection exceeds ITS cap — `maxBatchSize`,
 * or the shared `MAX_BATCH_SIZE` for danger actions that set none — with an inline
 * cap-exceeded notice naming that cap.
 *
 * Renders `null` when there are no bulk actions or nothing is selected, so the
 * default grid render is unchanged.
 */

import { Button } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { MAX_BATCH_SIZE } from '@/shared/api/createBatchOperation';
import { useDataGridContext } from '../context';
import type { BulkAction } from '../types';
import './../styles/data-grid.css';

export function BulkActionBar<TRow>() {
  const { t } = useI18n('data-grid');
  const { selection, bulkActions } = useDataGridContext<TRow>();

  if (!bulkActions || selection.count === 0) return null;

  // Each action's own cap: explicit `maxBatchSize`, else the shared cap for danger
  // actions (the historical behaviour), else none.
  const capOf = (a: BulkAction): number | undefined =>
    a.maxBatchSize ?? (a.variant === 'danger' ? MAX_BATCH_SIZE : undefined);
  const overCap = (a: BulkAction) => {
    const cap = capOf(a);
    return cap !== undefined && selection.count > cap;
  };
  // The notice names the smallest cap the selection exceeds.
  const exceeded = bulkActions
    .filter(overCap)
    .map((a) => capOf(a) as number)
    .sort((x, y) => x - y)[0];

  return (
    <div
      className="dg-bulkbar"
      role="region"
      aria-label={t('SELECTION.N_SELECTED', { count: selection.count })}
    >
      <span className="text-sm">{t('SELECTION.N_SELECTED', { count: selection.count })}</span>
      <div className="dg-bulkbar-actions">
        {bulkActions.map((a) => (
          <Button
            key={a.id}
            size="sm"
            variant={a.variant === 'danger' ? 'danger' : 'ghost'}
            isDisabled={Boolean(a.isDisabled) || overCap(a)}
            onPress={() => a.onAction(selection.selectedIds)}
          >
            {a.icon}
            {a.label}
          </Button>
        ))}
        <Button size="sm" variant="ghost" onPress={selection.clear}>
          {t('SELECTION.CLEAR')}
        </Button>
      </div>
      {exceeded !== undefined && (
        <span className="text-xs text-status-error-text">
          {t('SELECTION.CAP_EXCEEDED', { max: exceeded })}
        </span>
      )}
    </div>
  );
}
