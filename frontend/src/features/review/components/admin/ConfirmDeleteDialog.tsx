/**
 * ConfirmDeleteDialog — reusable destructive-action confirmation for the review
 * admin surfaces (type / queue delete). Small, controlled, i18n-driven.
 */

import { useI18n } from '@/i18n';
import { Button, Dialog } from '@/shared/components/ui/primitives';

export interface ConfirmDeleteDialogProps {
  isOpen: boolean;
  onClose: () => void;
  onConfirm: () => void;
  title: string;
  message: string;
  isPending?: boolean;
}

export function ConfirmDeleteDialog({
  isOpen,
  onClose,
  onConfirm,
  title,
  message,
  isPending = false,
}: ConfirmDeleteDialogProps) {
  const { t } = useI18n('common');

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="sm" aria-label={title}>
      <h2 className="text-lg font-semibold text-[var(--color-text)]">{title}</h2>
      <p className="mt-2 text-sm text-[var(--color-text-secondary)]">{message}</p>
      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" onPress={onClose}>
          {t('ACTIONS.CANCEL')}
        </Button>
        <Button variant="danger" onPress={onConfirm} isDisabled={isPending}>
          {t('ACTIONS.DELETE')}
        </Button>
      </div>
    </Dialog>
  );
}
