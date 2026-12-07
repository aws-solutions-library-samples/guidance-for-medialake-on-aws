/**
 * Data Grid — global search box.
 *
 * Drives the controller's global filter. Mounted by the Toolbar when the
 * `globalFilter` feature is enabled.
 */

import { Input } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useDataGridContext } from '../context';

export function Search<TRow>() {
  const { t } = useI18n('data-grid');
  const { state, actions } = useDataGridContext<TRow>();

  return (
    <Input
      type="search"
      aria-label={t('SEARCH.PLACEHOLDER')}
      placeholder={t('SEARCH.PLACEHOLDER')}
      value={state.globalFilter}
      onChange={(value) => actions.setGlobalFilter(value)}
      className="max-w-xs"
    />
  );
}
