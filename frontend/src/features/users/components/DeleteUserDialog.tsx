/**
 * DeleteUserDialog
 *
 * Confirmation dialog for permanently deleting a user.
 */

import { useI18n } from '@/i18n';
import { Dialog, Button } from '@/shared/components/ui/primitives';
import type { UserSummary } from '../types/users.types';
import { userDisplayName } from './users-columns';

interface DeleteUserDialogProps {
  isOpen: boolean;
  onClose: () => void;
  onConfirm: () => void;
  isPending: boolean;
  /** Who is being deleted. A permanent action must name its target. */
  user: Pick<UserSummary, 'email' | 'givenName' | 'familyName'>;
}

export function DeleteUserDialog({
  isOpen,
  onClose,
  onConfirm,
  isPending,
  user,
}: DeleteUserDialogProps) {
  const { t } = useI18n('settings');
  const name = userDisplayName(user);

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="sm">
      <h2 className="text-lg font-semibold text-text mb-2">{t('USERS.DELETE_USER')}</h2>
      <p className="text-sm text-text-secondary mb-2">{t('USERS.CONFIRM_DELETE')}</p>
      <p className="text-sm text-text mb-4">
        <span className="font-medium">{name}</span>
        {name !== user.email && <span className="text-text-secondary"> · {user.email}</span>}
      </p>
      <div className="p-3 rounded-lg bg-danger/10 border border-danger/20 mb-4">
        <p className="text-sm text-danger">{t('common:ERRORS.IRREVERSIBLE')}</p>
      </div>
      <div className="flex justify-end gap-2">
        <Button variant="ghost" onPress={onClose} isDisabled={isPending}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button variant="danger" onPress={onConfirm} isDisabled={isPending}>
          {isPending ? t('common:LOADING.ACTION') : t('USERS.DELETE_USER')}
        </Button>
      </div>
    </Dialog>
  );
}
