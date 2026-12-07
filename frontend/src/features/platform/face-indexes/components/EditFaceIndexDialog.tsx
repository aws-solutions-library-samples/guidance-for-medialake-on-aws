/**
 * EditFaceIndexDialog — rename, re-route entity types, toggle searchability.
 *
 * Nothing here moves a stored face. Re-routing a type changes where FUTURE identities
 * of that type enroll; identities already homed elsewhere stay put. The dialog says so
 * because the word "associate" invites the other reading.
 */

import { useCallback, useState } from 'react';
import { Pencil } from 'lucide-react';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { Button, Dialog, toast } from '@/shared/components/ui/primitives';
import { useUpdateFaceIndex } from '../api';
import type { FaceIndex, UpdateFaceIndexInput } from '../types';
import { FaceIndexForm, type FaceIndexFormValues } from './FaceIndexForm';

interface EditFaceIndexDialogProps {
  tenantId: string;
  index: FaceIndex;
  indexes: FaceIndex[];
  onClose: () => void;
}

export function EditFaceIndexDialog({
  tenantId,
  index,
  indexes,
  onClose,
}: EditFaceIndexDialogProps) {
  const { t } = useI18n(['settings', 'common']);
  const [values, setValues] = useState<FaceIndexFormValues>({
    displayName: index.displayName,
    associatedEntityTypes: index.associatedEntityTypes,
    searchable: index.searchable,
  });
  const update = useUpdateFaceIndex(tenantId);

  const isValid = values.displayName.trim() !== '';

  const handleSubmit = useCallback(() => {
    if (!isValid) return;
    // Send only what changed: the backend treats an omitted field as "leave it", and
    // an unchanged `associatedEntityTypes` would still rewrite every route row.
    const input: UpdateFaceIndexInput = {};
    const name = values.displayName.trim();
    if (name !== index.displayName) input.displayName = name;
    if (values.searchable !== index.searchable) input.searchable = values.searchable;
    const sameTypes =
      values.associatedEntityTypes.length === index.associatedEntityTypes.length &&
      values.associatedEntityTypes.every((type) => index.associatedEntityTypes.includes(type));
    if (!sameTypes) input.associatedEntityTypes = values.associatedEntityTypes;

    if (Object.keys(input).length === 0) {
      onClose();
      return;
    }

    update.mutate(
      { indexSlug: index.indexSlug, input },
      {
        onSuccess: () => {
          logger.info('[EditFaceIndexDialog] Face index updated', {
            tenantId,
            indexSlug: index.indexSlug,
            fields: Object.keys(input),
          });
          toast.success(t('FACE_INDEXES.TOAST.UPDATED', { name }));
          onClose();
        },
        onError: (error) => {
          logger.error('[EditFaceIndexDialog] Update failed', {
            tenantId,
            indexSlug: index.indexSlug,
            error,
          });
          toast.error(t('FACE_INDEXES.TOAST.UPDATE_FAILED'));
        },
      }
    );
  }, [isValid, values, index, update, tenantId, t, onClose]);

  return (
    <Dialog
      isOpen
      onClose={onClose}
      size="lg"
      aria-label={t('FACE_INDEXES.EDIT_TITLE', { name: index.displayName })}
    >
      <div className="flex items-center gap-2 mb-1">
        <Pencil className="w-5 h-5 text-primary" aria-hidden="true" />
        <h2 className="text-lg font-semibold text-text">
          {t('FACE_INDEXES.EDIT_TITLE', { name: index.displayName })}
        </h2>
      </div>
      <p className="font-mono text-xs text-text-secondary mb-4">{index.indexSlug}</p>

      <FaceIndexForm
        values={values}
        onChange={setValues}
        indexes={indexes}
        currentSlug={index.indexSlug}
        isDisabled={update.isPending}
      />

      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" onPress={onClose} isDisabled={update.isPending}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button
          variant="primary"
          onPress={handleSubmit}
          isDisabled={!isValid || update.isPending}
          data-testid="face-index-edit-submit"
        >
          {update.isPending ? t('common:STATUS.LOADING') : t('common:ACTIONS.SAVE')}
        </Button>
      </div>
    </Dialog>
  );
}
