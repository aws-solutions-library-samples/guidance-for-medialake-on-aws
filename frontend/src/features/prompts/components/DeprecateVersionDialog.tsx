/**
 * Deprecate-version dialog — marks a published version deprecated (existing
 * references keep working). Mounted only while open.
 */

import { useState } from 'react';
import { useI18n } from '@/i18n';
import { Button, Dialog, TextArea } from '@/shared/components/ui/primitives';

interface DeprecateVersionDialogProps {
  isPending: boolean;
  version: number;
  onClose: () => void;
  onConfirm: (message: string) => void;
}

export function DeprecateVersionDialog({
  isPending,
  version,
  onClose,
  onConfirm,
}: DeprecateVersionDialogProps) {
  const { t } = useI18n(['prompts', 'common']);
  const [message, setMessage] = useState('');

  return (
    <Dialog isOpen onClose={onClose} size="md" aria-label={t('VERSIONS.DEPRECATE_DIALOG_TITLE')}>
      <div className="space-y-4">
        <h2 className="text-lg font-semibold text-text">{t('VERSIONS.DEPRECATE_DIALOG_TITLE')}</h2>
        <p className="text-sm text-text-secondary">{t('VERSIONS.DEPRECATE_DESC', { version })}</p>
        <TextArea
          label={t('VERSIONS.DEPRECATE_MESSAGE')}
          value={message}
          onChange={setMessage}
          rows={3}
        />
        <div className="flex justify-end gap-2 pt-2">
          <Button variant="ghost" onPress={onClose}>
            {t('ACTIONS.CANCEL')}
          </Button>
          <Button
            variant="danger"
            onPress={() => onConfirm(message.trim())}
            isDisabled={isPending}
            isPending={isPending}
          >
            {t('VERSIONS.DEPRECATE')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}
