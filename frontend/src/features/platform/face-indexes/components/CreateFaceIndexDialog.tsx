/**
 * CreateFaceIndexDialog — a new custom face index for one tenant.
 *
 * The slug is the only thing that cannot be changed later (it is part of the
 * Rekognition collection id), so the form shows the sanitized slug that will actually
 * be stored as the administrator types, and refuses the obvious mistakes — empty,
 * reserved, or already taken — before the request goes out. The backend re-validates
 * all of it; this is about not making somebody wait for a 409 to learn a slug is used.
 */

import { useCallback, useState } from 'react';
import { ScanFace } from 'lucide-react';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { Button, Dialog, Input, toast } from '@/shared/components/ui/primitives';
import { useCreateFaceIndex } from '../api';
import {
  RESERVED_INDEX_SLUG,
  sanitizeIndexSlug,
  type CreateFaceIndexInput,
  type FaceIndex,
} from '../types';
import { FaceIndexForm, type FaceIndexFormValues } from './FaceIndexForm';

interface CreateFaceIndexDialogProps {
  tenantId: string;
  isOpen: boolean;
  onClose: () => void;
  indexes: FaceIndex[];
}

const EMPTY: FaceIndexFormValues = { displayName: '', associatedEntityTypes: [], searchable: true };

export function CreateFaceIndexDialog({
  tenantId,
  isOpen,
  onClose,
  indexes,
}: CreateFaceIndexDialogProps) {
  const { t } = useI18n(['settings', 'common']);
  const [rawSlug, setRawSlug] = useState('');
  const [values, setValues] = useState<FaceIndexFormValues>(EMPTY);
  const create = useCreateFaceIndex(tenantId);

  const slug = sanitizeIndexSlug(rawSlug);
  const takenSlugs = new Set(indexes.map((index) => index.indexSlug));

  let slugError = '';
  if (rawSlug.trim() && !slug) slugError = t('FACE_INDEXES.FORM.SLUG_INVALID');
  else if (slug === RESERVED_INDEX_SLUG) slugError = t('FACE_INDEXES.FORM.SLUG_RESERVED');
  else if (slug && takenSlugs.has(slug)) slugError = t('FACE_INDEXES.FORM.SLUG_TAKEN');

  const isValid = slug !== '' && slugError === '' && values.displayName.trim() !== '';

  const reset = useCallback(() => {
    setRawSlug('');
    setValues(EMPTY);
  }, []);

  const handleClose = useCallback(() => {
    reset();
    onClose();
  }, [reset, onClose]);

  const handleSubmit = useCallback(() => {
    if (!isValid) return;
    const input: CreateFaceIndexInput = {
      indexSlug: slug,
      displayName: values.displayName.trim(),
      associatedEntityTypes: values.associatedEntityTypes,
      searchable: values.searchable,
    };
    create.mutate(input, {
      onSuccess: (created) => {
        logger.info('[CreateFaceIndexDialog] Face index created', {
          tenantId,
          indexSlug: created.indexSlug,
        });
        toast.success(t('FACE_INDEXES.TOAST.CREATED', { name: created.displayName }));
        handleClose();
      },
      onError: (error) => {
        logger.error('[CreateFaceIndexDialog] Create failed', { tenantId, slug, error });
        toast.error(t('FACE_INDEXES.TOAST.CREATE_FAILED'));
      },
    });
  }, [isValid, slug, values, create, tenantId, t, handleClose]);

  return (
    <Dialog isOpen={isOpen} onClose={handleClose} size="lg" aria-label={t('FACE_INDEXES.CREATE')}>
      <div className="flex items-center gap-2 mb-4">
        <ScanFace className="w-5 h-5 text-primary" aria-hidden="true" />
        <h2 className="text-lg font-semibold text-text">{t('FACE_INDEXES.CREATE')}</h2>
      </div>

      <div className="space-y-5">
        <div className="space-y-1.5">
          <Input
            label={t('FACE_INDEXES.FORM.SLUG')}
            value={rawSlug}
            onChange={setRawSlug}
            maxLength={64}
            inputClassName="font-mono"
            isInvalid={slugError !== ''}
            isDisabled={create.isPending}
            isRequired
            autoFocus
          />
          {slugError ? (
            <p className="text-xs text-danger" role="alert">
              {slugError}
            </p>
          ) : slug && slug !== rawSlug ? (
            <p className="text-xs text-text-secondary">
              {t('FACE_INDEXES.FORM.SLUG_WILL_BE', { slug })}
            </p>
          ) : (
            <p className="text-xs text-text-secondary">{t('FACE_INDEXES.FORM.SLUG_HELP')}</p>
          )}
        </div>

        <FaceIndexForm
          values={values}
          onChange={setValues}
          indexes={indexes}
          isDisabled={create.isPending}
        />
      </div>

      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" onPress={handleClose} isDisabled={create.isPending}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button
          variant="primary"
          onPress={handleSubmit}
          isDisabled={!isValid || create.isPending}
          data-testid="face-index-create-submit"
        >
          {create.isPending ? t('common:STATUS.LOADING') : t('FACE_INDEXES.CREATE')}
        </Button>
      </div>
    </Dialog>
  );
}
