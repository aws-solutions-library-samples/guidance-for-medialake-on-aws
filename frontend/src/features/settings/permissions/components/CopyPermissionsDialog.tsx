/**
 * CopyPermissionsDialog
 *
 * Dialog with source/target dropdowns and overwrite warning
 * for copying permissions between permission sets.
 */

import { useState } from 'react';
import { Button, Dialog, Select, SelectItem } from '@/shared/components/ui/primitives';
import { AlertTriangle } from 'lucide-react';
import { useI18n } from '@/i18n';
import type { PermissionSet } from '../types';

interface CopyPermissionsDialogProps {
  isOpen: boolean;
  onClose: () => void;
  onCopy: (sourceId: string, targetId: string) => void;
  permissionSets: PermissionSet[];
  isPending?: boolean;
}

export function CopyPermissionsDialog({
  isOpen,
  onClose,
  onCopy,
  permissionSets,
  isPending,
}: CopyPermissionsDialogProps) {
  const { t } = useI18n(['permissions', 'common']);
  const [sourceId, setSourceId] = useState('');
  const [targetId, setTargetId] = useState('');

  const activeSets = permissionSets.filter((s) => s.status === 'active');
  const isValid = sourceId && targetId && sourceId !== targetId;

  const handleCopy = () => {
    if (isValid) {
      onCopy(sourceId, targetId);
    }
  };

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="md">
      <h2 className="text-lg font-semibold text-[var(--color-text)]">
        {t('PERMISSION_SETS.COPY_PERMISSIONS_TITLE')}
      </h2>

      <div className="mt-4 space-y-4">
        <Select
          label={t('PERMISSION_SETS.COPY_SOURCE')}
          selectedKey={sourceId}
          onSelectionChange={(key) => setSourceId(String(key))}
          placeholder={t('PERMISSION_SETS.SELECT_SOURCE')}
          items={activeSets}
        >
          {(item) => <SelectItem id={item.permissionSetId}>{item.name}</SelectItem>}
        </Select>

        <Select
          label={t('PERMISSION_SETS.COPY_TARGET')}
          selectedKey={targetId}
          onSelectionChange={(key) => setTargetId(String(key))}
          placeholder={t('PERMISSION_SETS.SELECT_TARGET')}
          items={activeSets.filter((s) => s.permissionSetId !== sourceId)}
        >
          {(item) => <SelectItem id={item.permissionSetId}>{item.name}</SelectItem>}
        </Select>

        {isValid && (
          <div className="flex items-center gap-2 rounded-lg bg-warning/10 border border-warning/30 px-3 py-2">
            <AlertTriangle className="w-4 h-4 text-warning shrink-0" />
            <span className="text-xs text-[var(--color-text)]">
              {t('PERMISSION_SETS.COPY_OVERWRITE_WARNING')}
            </span>
          </div>
        )}
      </div>

      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" onPress={onClose}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button variant="primary" onPress={handleCopy} isDisabled={!isValid} isPending={isPending}>
          {t('common:ACTIONS.COPY')}
        </Button>
      </div>
    </Dialog>
  );
}
