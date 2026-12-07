/**
 * Duplicate-prompt dialog (single field: the new name).
 */

import { useCallback, useState } from 'react';
import { useI18n } from '@/i18n';
import { Button, Dialog, Input } from '@/shared/components/ui/primitives';

interface DuplicatePromptDialogProps {
  isPending: boolean;
  sourceName: string;
  onClose: () => void;
  onSubmit: (name: string) => void;
}

export function DuplicatePromptDialog({
  isPending,
  sourceName,
  onClose,
  onSubmit,
}: DuplicatePromptDialogProps) {
  const { t } = useI18n(['prompts', 'common']);
  // Mounted only while open (see parent), so the initializer seeds correctly per open.
  const [name, setName] = useState(() =>
    sourceName ? t('DUPLICATE_DIALOG.COPY_NAME', { name: sourceName }) : ''
  );

  const isValid = name.trim().length > 0;

  const handleSubmit = useCallback(() => {
    if (isValid) onSubmit(name.trim());
  }, [isValid, name, onSubmit]);

  return (
    <Dialog isOpen onClose={onClose} size="md" aria-label={t('DUPLICATE_DIALOG.TITLE')}>
      <div className="space-y-4">
        <h2 className="text-lg font-semibold text-text">{t('DUPLICATE_DIALOG.TITLE')}</h2>
        <p className="text-sm text-text-secondary">
          {t('DUPLICATE_DIALOG.DESC', { name: sourceName })}
        </p>
        <Input
          label={t('DUPLICATE_DIALOG.NAME')}
          value={name}
          onChange={setName}
          autoFocus
          maxLength={100}
        />
        <div className="flex justify-end gap-2 pt-2">
          <Button variant="ghost" onPress={onClose}>
            {t('ACTIONS.CANCEL')}
          </Button>
          <Button
            variant="primary"
            onPress={handleSubmit}
            isDisabled={!isValid || isPending}
            isPending={isPending}
          >
            {t('DUPLICATE_DIALOG.SUBMIT')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}
