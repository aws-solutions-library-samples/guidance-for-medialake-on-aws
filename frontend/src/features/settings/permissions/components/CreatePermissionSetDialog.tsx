/**
 * CreatePermissionSetDialog
 *
 * Dialog for creating a new permission set with name, description,
 * and optional "copy from" source.
 */

import { useState } from 'react';
import { Button, Dialog, Input, Select, SelectItem } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import type { PermissionSet } from '../types';

interface CreatePermissionSetDialogProps {
  isOpen: boolean;
  onClose: () => void;
  onCreate: (data: { name: string; description: string; copyFromId?: string }) => void;
  existingSets: PermissionSet[];
  isPending?: boolean;
}

export function CreatePermissionSetDialog({
  isOpen,
  onClose,
  onCreate,
  existingSets,
  isPending,
}: CreatePermissionSetDialogProps) {
  const { t } = useI18n(['permissions', 'common']);
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [copyFromId, setCopyFromId] = useState<string>('');

  const handleSubmit = () => {
    onCreate({
      name: name.trim(),
      description: description.trim(),
      copyFromId: copyFromId || undefined,
    });
  };

  const handleClose = () => {
    setName('');
    setDescription('');
    setCopyFromId('');
    onClose();
  };

  const isValid = name.trim().length > 0;

  return (
    <Dialog isOpen={isOpen} onClose={handleClose} size="md">
      <h2 className="text-lg font-semibold text-[var(--color-text)]">
        {t('PERMISSION_SETS.CREATE_TITLE')}
      </h2>

      <div className="mt-4 space-y-4">
        <Input
          label={t('common:LABELS.NAME')}
          value={name}
          onChange={(v) => setName(v)}
          placeholder={t('PERMISSION_SETS.NAME_PLACEHOLDER')}
          autoFocus
        />

        <Input
          label={t('common:LABELS.DESCRIPTION')}
          value={description}
          onChange={(v) => setDescription(v)}
          placeholder={t('PERMISSION_SETS.DESCRIPTION_PLACEHOLDER')}
        />

        <Select
          label={t('PERMISSION_SETS.COPY_FROM')}
          selectedKey={copyFromId}
          onSelectionChange={(key) => setCopyFromId(String(key))}
          placeholder={t('PERMISSION_SETS.COPY_FROM_PLACEHOLDER')}
          items={existingSets.filter((s) => s.status === 'active')}
        >
          {(item) => <SelectItem id={item.permissionSetId}>{item.name}</SelectItem>}
        </Select>
      </div>

      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" onPress={handleClose}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button
          variant="primary"
          onPress={handleSubmit}
          isDisabled={!isValid}
          isPending={isPending}
        >
          {t('common:ACTIONS.CREATE')}
        </Button>
      </div>
    </Dialog>
  );
}
