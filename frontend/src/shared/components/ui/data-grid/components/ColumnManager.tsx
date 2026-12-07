/**
 * Data Grid — column manager.
 *
 * A toolbar popover for reordering visible columns. The sortable list that
 * actually pulls in `@dnd-kit` is code-split via `React.lazy`, so the drag
 * machinery stays out of the base data-grid bundle and only loads when a user
 * opens the manager. Mounted by the Toolbar when `toolbar.hasColumnManager`
 * (i.e. the `reordering` feature) is enabled.
 */

import { lazy, Suspense } from 'react';
import { Columns3 } from 'lucide-react';
import { Button, Popover } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';

const SortableColumnList = lazy(() => import('./SortableColumnList'));

export function ColumnManager() {
  const { t } = useI18n('data-grid');

  return (
    <Popover
      trigger={
        <Button size="sm" variant="ghost">
          <Columns3 size={14} />
          {t('COLUMN.MANAGE')}
        </Button>
      }
    >
      <Suspense
        fallback={<div className="p-2 text-sm text-text-secondary">{t('STATE.LOADING')}</div>}
      >
        <SortableColumnList />
      </Suspense>
    </Popover>
  );
}
