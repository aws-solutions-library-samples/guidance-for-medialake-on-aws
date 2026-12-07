/**
 * WidgetNoAccess Component
 *
 * Rendered when a widget type is not present in the server definitions
 * catalog — the server filtered it out because the user lacks the data
 * source permission. Shows a lock icon and an explanatory message instead
 * of the widget content.
 */

import { Lock } from 'lucide-react';
import { useI18n } from '@/i18n';

export function WidgetNoAccess() {
  const { t } = useI18n('dashboard');
  return (
    <div className="flex flex-col items-center justify-center h-full py-8 px-4 text-center">
      <Lock className="w-10 h-10 text-text-secondary mb-3" />
      <p className="text-sm font-medium text-text-secondary">{t('WIDGETS.NO_ACCESS_TITLE')}</p>
      <p className="text-xs text-text-secondary mt-1 max-w-[200px]">
        {t('WIDGETS.NO_ACCESS_DESC')}
      </p>
    </div>
  );
}
