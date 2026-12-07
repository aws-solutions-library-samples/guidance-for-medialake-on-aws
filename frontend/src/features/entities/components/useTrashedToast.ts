/**
 * The "Moved to Trash" toast, with an Undo that restores the entity.
 *
 * Toasts sit top-right, which on the entity page is where the Trash banner's Restore
 * button is: for the toast's lifetime the banner's button was covered .
 * The toast now carries the restore itself, so the way back is never hidden, and the
 * same Undo serves the browse grid, where there is no banner at all.
 */

import { useCallback } from 'react';
import { useI18n } from '@/i18n';
import { usePermission } from '@/authorization';
import { toast } from '@/shared/components/ui/primitives';
import { ENTITY_LIFECYCLE_ERRORS, useRestoreEntities } from '../api/lifecycle';
import { trashedMessage } from '../model/trashConfirm';

export function useTrashedToast(): (entity: { id: string; name?: string }) => void {
  const { t } = useI18n('entities');
  const { can } = usePermission();
  const restore = useRestoreEntities();
  const mayRestore = can('restore', 'Entity');

  return useCallback(
    (entity) => {
      // One id per move, so Undo can close the toast it was pressed in.
      const toastId = `entity-trashed:${entity.id}:${Date.now()}`;
      const undo = async () => {
        toast.dismiss(toastId);
        const [outcome] = await restore.mutateAsync([entity.id]);
        if (outcome?.ok) {
          toast.success(t('TRASH.RESTORED_ONE', { name: entity.name ?? '' }));
        } else if (outcome?.code === ENTITY_LIFECYCLE_ERRORS.ENTITY_TYPE_UNAVAILABLE) {
          toast.error(t('TRASH.RESTORE_TYPE_UNAVAILABLE'));
        } else {
          toast.error(t('TRASH.RESTORE_FAILED', { count: 1 }));
        }
      };
      toast.success(trashedMessage(t, entity.name), {
        id: toastId,
        // A caller who may not restore gets the plain confirmation, not a dead button.
        action: mayRestore ? { label: t('TRASH.UNDO'), onClick: () => void undo() } : undefined,
      });
    },
    [mayRestore, restore, t]
  );
}
