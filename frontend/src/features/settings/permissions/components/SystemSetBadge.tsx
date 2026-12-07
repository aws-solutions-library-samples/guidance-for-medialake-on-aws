/**
 * SystemSetBadge
 *
 * Displays a "System" chip with a lock icon for system-managed permission sets.
 */

import { Chip } from '@/shared/components/ui/primitives';
import { Lock } from 'lucide-react';
import { useI18n } from '@/i18n';

export function SystemSetBadge() {
  const { t } = useI18n('permissions');

  return (
    <Chip size="sm" className="bg-[var(--color-primary)]/15 text-[var(--color-primary)] gap-1">
      <Lock className="w-3 h-3" />
      {t('SYSTEM_SETS.BADGE')}
    </Chip>
  );
}
