/**
 * BulkDeleteUsersDialog
 *
 * Confirmation for deleting several users at once. Mirrors `DeleteUserDialog`,
 * with the count stated in the prompt — a bulk delete is the one grid action
 * where the blast radius is not visible from the button that triggers it, and it
 * cascades server-side (memberships, profile, settings, favorites) and cannot be
 * undone.
 */

import { useI18n } from '@/i18n';
import { Dialog, Button } from '@/shared/components/ui/primitives';

interface BulkDeleteUsersDialogProps {
  isOpen: boolean;
  count: number;
  isPending: boolean;
  onClose: () => void;
  onConfirm: () => void;
}

export function BulkDeleteUsersDialog({
  isOpen,
  count,
  isPending,
  onClose,
  onConfirm,
}: BulkDeleteUsersDialogProps) {
  const { t } = useI18n(['settings', 'common']);

  return (
    // Named explicitly: the visible title is an `h2`, which sets no
    // `aria-labelledby`, so without this RAC warns on open and a screen reader
    // announces an unlabelled dialog.
    <Dialog isOpen={isOpen} onClose={onClose} size="sm" aria-label={t('USERS.BULK.DELETE')}>
      <h2 className="text-lg font-semibold text-text mb-2">{t('USERS.BULK.DELETE')}</h2>
      <p className="text-sm text-text-secondary mb-4">
        {t('USERS.BULK.CONFIRM_DELETE', { count })}
      </p>
      <div className="p-3 rounded-lg bg-danger/10 border border-danger/20 mb-4">
        <p className="text-sm text-danger">{t('common:ERRORS.IRREVERSIBLE')}</p>
      </div>
      <div className="flex justify-end gap-2">
        <Button variant="ghost" onPress={onClose} isDisabled={isPending}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button variant="danger" onPress={onConfirm} isDisabled={isPending}>
          {isPending ? t('common:LOADING.ACTION') : t('USERS.BULK.DELETE')}
        </Button>
      </div>
    </Dialog>
  );
}
