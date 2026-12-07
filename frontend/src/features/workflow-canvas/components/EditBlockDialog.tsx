/**
 * EditBlockDialog — rename and re-describe a tenant block.
 *
 * Contents are changed by selecting nodes and choosing "Save as block…" →
 * "Replace an existing block", not here: editing a subgraph through a form would
 * be a second, worse canvas.
 */

import { memo, useState } from 'react';
import { Button, Dialog, Input, TextArea, toast } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useApiError } from '@/shared/api';
import { useUpdateBlock, type Block } from '../api/blockHooks';

export const EditBlockDialog = memo(({ block, onClose }: { block: Block; onClose: () => void }) => {
  const { t } = useI18n('workflows');
  const { handleError } = useApiError();
  const update = useUpdateBlock();
  const [name, setName] = useState(block.name);
  const [description, setDescription] = useState(block.description);
  const changed = name.trim() !== block.name || description.trim() !== block.description;

  const save = async () => {
    try {
      await update.mutateAsync({
        blockId: block.blockId,
        body: {
          name: name.trim(),
          description: description.trim(),
          expectedRevision: block.revision,
        },
      });
      toast.success(t('BLOCKS.UPDATED', { name: name.trim() }));
      onClose();
    } catch (error) {
      handleError(error);
    }
  };

  return (
    <Dialog isOpen onClose={onClose} size="md" aria-label={t('BLOCKS.EDIT_TITLE')}>
      <div className="flex flex-col gap-4">
        <div>
          <h2 className="text-lg font-semibold text-text">{t('BLOCKS.EDIT_TITLE')}</h2>
          <p className="mt-1 text-sm text-text-secondary">{t('BLOCKS.EDIT_DESCRIPTION')}</p>
        </div>
        <Input label={t('BLOCKS.NAME')} value={name} onChange={setName} autoFocus isRequired />
        <TextArea
          label={t('BLOCKS.DESCRIPTION')}
          value={description}
          onChange={setDescription}
          rows={3}
        />
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onPress={onClose} isDisabled={update.isPending}>
            {t('common:ACTIONS.CANCEL')}
          </Button>
          <Button
            variant="primary"
            onPress={save}
            isDisabled={!changed || !name.trim() || update.isPending}
          >
            {t('common:ACTIONS.SAVE')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
});
EditBlockDialog.displayName = 'EditBlockDialog';
