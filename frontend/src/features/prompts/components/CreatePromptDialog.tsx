/**
 * Create-prompt dialog — catalog metadata only.
 *
 * `category` is deliberately absent: it is authored as part of the *content*
 * (see `FacetsEditor`), and a prompt has no content until its draft is edited, so
 * asking here would collect a facet the create endpoint does not accept.
 */

import { useCallback, useState } from 'react';
import { useI18n } from '@/i18n';
import { Button, Dialog, Input, TextArea } from '@/shared/components/ui/primitives';
import type { CreatePromptInput } from '../types';

interface CreatePromptDialogProps {
  isOpen: boolean;
  isPending: boolean;
  onClose: () => void;
  onSubmit: (input: CreatePromptInput) => void;
}

export function CreatePromptDialog({
  isOpen,
  isPending,
  onClose,
  onSubmit,
}: CreatePromptDialogProps) {
  const { t } = useI18n(['prompts', 'common']);
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [tags, setTags] = useState('');

  const isValid = name.trim().length > 0;

  const handleSubmit = useCallback(() => {
    if (!isValid) return;
    onSubmit({
      name: name.trim(),
      description: description.trim() || undefined,
      tags: tags
        .split(',')
        .map((tag) => tag.trim())
        .filter(Boolean),
    });
  }, [isValid, name, description, tags, onSubmit]);

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="lg" aria-label={t('CREATE_DIALOG.TITLE')}>
      <div className="space-y-4">
        <h2 className="text-lg font-semibold text-text">{t('CREATE_DIALOG.TITLE')}</h2>
        <p className="text-sm text-text-secondary">{t('CREATE_DIALOG.DESC')}</p>
        <Input
          label={t('CREATE_DIALOG.NAME')}
          value={name}
          onChange={setName}
          placeholder={t('CREATE_DIALOG.NAME_PLACEHOLDER')}
          autoFocus
          maxLength={100}
        />
        <TextArea
          label={t('CREATE_DIALOG.DESCRIPTION')}
          value={description}
          onChange={setDescription}
          placeholder={t('CREATE_DIALOG.DESCRIPTION_PLACEHOLDER')}
          rows={3}
        />
        <Input
          label={t('CREATE_DIALOG.TAGS')}
          value={tags}
          onChange={setTags}
          placeholder={t('CREATE_DIALOG.TAGS_PLACEHOLDER')}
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
            {t('CREATE_DIALOG.SUBMIT')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}
