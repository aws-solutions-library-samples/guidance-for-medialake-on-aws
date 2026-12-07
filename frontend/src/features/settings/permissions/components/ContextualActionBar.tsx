/**
 * ContextualActionBar
 *
 * Two states:
 * - Default: search input + status chip + last updated date
 * - Changes: warning bar with change count + undo/discard/save buttons
 */

import { Button, Chip, Input } from '@/shared/components/ui/primitives';
import { Search, AlertTriangle, Undo2, X, Save } from 'lucide-react';
import { useI18n } from '@/i18n';
import { formatDate } from '@/features/asset-detail/utils/metadata-formatters';

interface ContextualActionBarProps {
  isDirty: boolean;
  changeCount: number;
  onUndo: () => void;
  onDiscard: () => void;
  onSave: () => void;
  isSaving?: boolean;
  search: string;
  onSearchChange: (value: string) => void;
  status?: string;
  updatedAt?: string;
}

export function ContextualActionBar({
  isDirty,
  changeCount,
  onUndo,
  onDiscard,
  onSave,
  isSaving,
  search,
  onSearchChange,
  status,
  updatedAt,
}: ContextualActionBarProps) {
  const { t } = useI18n(['permissions', 'common']);

  if (isDirty) {
    return (
      <div className="flex items-center justify-between gap-4 rounded-lg bg-warning/10 border border-warning/30 px-4 py-2.5">
        <div className="flex items-center gap-2">
          <AlertTriangle className="w-4 h-4 text-warning shrink-0" />
          <span className="text-sm text-[var(--color-text)]">
            {t('MATRIX.UNSAVED_CHANGES', { count: changeCount })}
          </span>
        </div>
        <div className="flex items-center gap-2">
          <Button variant="ghost" size="sm" onPress={onUndo}>
            <Undo2 className="w-4 h-4 mr-1" />
            {t('common:ACTIONS.UNDO')}
          </Button>
          <Button variant="ghost" size="sm" onPress={onDiscard}>
            <X className="w-4 h-4 mr-1" />
            {t('common:ACTIONS.DISCARD')}
          </Button>
          <Button variant="primary" size="sm" onPress={onSave} isPending={isSaving}>
            <Save className="w-4 h-4 mr-1" />
            {t('common:ACTIONS.SAVE')}
          </Button>
        </div>
      </div>
    );
  }

  return (
    <div className="flex items-center justify-between gap-4">
      <div className="relative max-w-xs flex-1">
        <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-[var(--color-text-secondary)]" />
        <Input
          value={search}
          onChange={onSearchChange}
          placeholder={t('MATRIX.SEARCH_PERMISSIONS')}
          className="pl-9"
          aria-label={t('common:ACTIONS.SEARCH')}
        />
      </div>
      <div className="flex items-center gap-3">
        {status && (
          <Chip
            size="sm"
            className={
              status === 'active' ? 'bg-success/15 text-success' : 'bg-warning/15 text-warning'
            }
          >
            {status === 'active' ? t('common:STATUS.ACTIVE') : t('PERMISSION_SETS.ARCHIVED')}
          </Chip>
        )}
        {updatedAt && (
          <span className="text-xs text-[var(--color-text-secondary)]">
            {formatDate(updatedAt)}
          </span>
        )}
      </div>
    </div>
  );
}
