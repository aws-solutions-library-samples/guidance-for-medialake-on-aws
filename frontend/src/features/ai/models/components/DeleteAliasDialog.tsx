/**
 * DeleteAliasDialog — confirm-delete dialog for an alias.
 */

import { Dialog, Button } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useDeleteAlias } from '../api';
import type { Alias } from '../types';

interface DeleteAliasDialogProps {
  isOpen: boolean;
  onClose: () => void;
  alias: Alias | null;
}

export function DeleteAliasDialog({ isOpen, onClose, alias }: DeleteAliasDialogProps) {
  const { t } = useI18n(['workflows', 'common']);
  const deleteAlias = useDeleteAlias();

  const handleDelete = () => {
    if (!alias) return;
    deleteAlias.mutate(alias.aliasId, { onSuccess: onClose });
  };

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="sm">
      <h2 className="text-lg font-semibold text-text">{t('AI_MODELS.ALIASES.DELETE_TITLE')}</h2>
      <p className="mt-2 text-[var(--color-text-secondary)]">
        {t('AI_MODELS.ALIASES.DELETE_NAME', { name: alias?.displayName ?? '' })}
      </p>
      <p className="mt-1 text-sm text-[var(--color-text-secondary)]">
        {t('AI_MODELS.ALIASES.DELETE_CONFIRM')}
      </p>
      <div className="flex justify-end gap-2 pt-4">
        <Button variant="ghost" onPress={onClose}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button variant="danger" onPress={handleDelete} isDisabled={deleteAlias.isPending}>
          {t('common:ACTIONS.DELETE')}
        </Button>
      </div>
    </Dialog>
  );
}
