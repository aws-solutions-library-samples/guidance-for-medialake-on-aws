/**
 * Publish-version dialog — freezes the current draft as an immutable version.
 * Mounted only while open so the releaseNotes field resets per open.
 */

import { useState } from 'react';
import { useI18n } from '@/i18n';
import { Button, Dialog, TextArea } from '@/shared/components/ui/primitives';

interface PublishVersionDialogProps {
  isPending: boolean;
  onClose: () => void;
  onConfirm: (releaseNotes: string) => void;
}

export function PublishVersionDialog({ isPending, onClose, onConfirm }: PublishVersionDialogProps) {
  const { t } = useI18n(['prompts', 'common']);
  const [releaseNotes, setChangelog] = useState('');

  return (
    <Dialog isOpen onClose={onClose} size="md" aria-label={t('VERSIONS.PUBLISH_DIALOG_TITLE')}>
      <div className="space-y-4">
        <h2 className="text-lg font-semibold text-text">{t('VERSIONS.PUBLISH_DIALOG_TITLE')}</h2>
        <p className="text-sm text-text-secondary">{t('VERSIONS.PUBLISH_DESC')}</p>
        <TextArea
          label={t('VERSIONS.CHANGELOG')}
          value={releaseNotes}
          onChange={setChangelog}
          placeholder={t('VERSIONS.CHANGELOG_PLACEHOLDER')}
          rows={4}
        />
        <div className="flex justify-end gap-2 pt-2">
          <Button variant="ghost" onPress={onClose}>
            {t('ACTIONS.CANCEL')}
          </Button>
          <Button
            variant="primary"
            onPress={() => onConfirm(releaseNotes.trim())}
            isDisabled={isPending}
            isPending={isPending}
          >
            {t('VERSIONS.PUBLISH')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}
