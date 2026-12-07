/**
 * Archive-prompt confirmation dialog.
 */

import { useI18n } from '@/i18n';
import { Button, Dialog } from '@/shared/components/ui/primitives';

interface ArchivePromptDialogProps {
  isOpen: boolean;
  isPending: boolean;
  promptName: string;
  onClose: () => void;
  onConfirm: () => void;
}

export function ArchivePromptDialog({
  isOpen,
  isPending,
  promptName,
  onClose,
  onConfirm,
}: ArchivePromptDialogProps) {
  const { t } = useI18n(['prompts', 'common']);

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="md" aria-label={t('ARCHIVE_DIALOG.TITLE')}>
      <div className="space-y-4">
        <h2 className="text-lg font-semibold text-text">{t('ARCHIVE_DIALOG.TITLE')}</h2>
        <p className="text-sm text-text-secondary">
          {t('ARCHIVE_DIALOG.DESC', { name: promptName })}
        </p>
        <div className="flex justify-end gap-2 pt-2">
          <Button variant="ghost" onPress={onClose}>
            {t('ACTIONS.CANCEL')}
          </Button>
          <Button variant="danger" onPress={onConfirm} isDisabled={isPending} isPending={isPending}>
            {t('ARCHIVE_DIALOG.CONFIRM')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}
