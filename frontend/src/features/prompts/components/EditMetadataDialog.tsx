/**
 * Edit-metadata dialog — rename / re-describe / re-tag a prompt.
 *
 * Only the three catalog fields `PATCH /prompts/{id}` accepts. Category and
 * modalities are content facets (edited in the draft, derived onto the catalog at
 * publish), so offering them here would let a rename silently disagree with the
 * published version.
 */

import { useCallback, useState } from 'react';
import { useI18n } from '@/i18n';
import { Button, Dialog, Input, TextArea } from '@/shared/components/ui/primitives';
import type { Prompt, UpdatePromptInput } from '../types';

interface EditMetadataDialogProps {
  isPending: boolean;
  prompt: Prompt;
  onClose: () => void;
  onSubmit: (input: UpdatePromptInput) => void;
}

export function EditMetadataDialog({
  isPending,
  prompt,
  onClose,
  onSubmit,
}: EditMetadataDialogProps) {
  const { t } = useI18n(['prompts', 'common']);
  // Mounted only while open (see parent), so initializers seed from the prompt per open.
  const [name, setName] = useState(prompt.name);
  const [description, setDescription] = useState(prompt.description ?? '');
  const [tags, setTags] = useState((prompt.tags ?? []).join(', '));

  const isValid = name.trim().length > 0;

  const handleSubmit = useCallback(() => {
    if (!isValid) return;
    onSubmit({
      name: name.trim(),
      description: description.trim(),
      tags: tags
        .split(',')
        .map((tag) => tag.trim())
        .filter(Boolean),
    });
  }, [isValid, name, description, tags, onSubmit]);

  return (
    <Dialog isOpen onClose={onClose} size="lg" aria-label={t('DETAIL.EDIT_METADATA')}>
      <div className="space-y-4">
        <h2 className="text-lg font-semibold text-text">{t('DETAIL.EDIT_METADATA')}</h2>
        <Input label={t('CREATE_DIALOG.NAME')} value={name} onChange={setName} maxLength={100} />
        <TextArea
          label={t('CREATE_DIALOG.DESCRIPTION')}
          value={description}
          onChange={setDescription}
          rows={3}
        />
        <Input label={t('CREATE_DIALOG.TAGS')} value={tags} onChange={setTags} />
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
            {t('ACTIONS.SAVE')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}
