/**
 * ResetPasswordDialog
 *
 * Confirms one of two related actions, depending on whether the target has ever
 * signed in:
 *
 * * a CONFIRMED user gets a password reset (Cognito emails a reset code);
 * * a still-pending user (`FORCE_CHANGE_PASSWORD`/`RESET_REQUIRED`) gets their
 *   invitation re-sent, because there is no password to reset yet — Cognito
 *   rejects `AdminResetUserPassword` for that state, so the service re-issues a
 *   temporary password instead.
 *
 * The backend picks between them on its own; this dialog exists to name which
 * one is about to happen, rather than promising a "reset" that will silently be
 * something else. Either way an email goes out to a real person, so it is
 * confirmed rather than fired from a single click.
 */

import { useI18n } from '@/i18n';
import { Dialog, Button } from '@/shared/components/ui/primitives';

interface ResetPasswordDialogProps {
  isOpen: boolean;
  onClose: () => void;
  onConfirm: () => void;
  isPending: boolean;
  /** The target user's email, shown so the admin confirms the right account. */
  email?: string;
  /**
   * True when the target has never signed in, so this re-sends the invitation
   * rather than resetting a password.
   */
  isInvitePending?: boolean;
}

export function ResetPasswordDialog({
  isOpen,
  onClose,
  onConfirm,
  isPending,
  email,
  isInvitePending = false,
}: ResetPasswordDialogProps) {
  const { t } = useI18n(['settings', 'common']);

  const title = isInvitePending ? t('USERS.RESEND_INVITE') : t('USERS.RESET_PASSWORD');
  const body = isInvitePending ? t('USERS.CONFIRM_RESEND_INVITE') : t('USERS.CONFIRM_RESET');

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="sm" aria-label={title}>
      <h2 className="text-lg font-semibold text-text mb-2">{title}</h2>
      <p className="text-sm text-text-secondary mb-2">{body}</p>
      {email && <p className="text-sm font-medium text-text mb-4">{email}</p>}
      <div className="flex justify-end gap-2">
        <Button variant="ghost" onPress={onClose} isDisabled={isPending}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button variant="primary" onPress={onConfirm} isDisabled={isPending}>
          {isPending ? t('common:LOADING.ACTION') : title}
        </Button>
      </div>
    </Dialog>
  );
}
