/**
 * ReviewTypesPage — review-type admin surface.
 *
 * List + create/edit form + delete-confirm. Gated behind `reviews:admin` at the
 * route (see routes/_layout/settings/review-types.tsx). Built-in types are
 * deactivate-only and non-deletable — enforced in the list (no Delete) and the
 * form (fields locked). Follows the settings-page convention: QueryErrorReset +
 * FeatureErrorBoundary, Surface panel header with a primary Create action.
 */

import { useCallback, useState } from 'react';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { Plus } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Surface, toast } from '@/shared/components/ui/primitives';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { logger } from '@/utils/logger';
import { useDeleteReviewType } from '../../api';
import type { ReviewType } from '../../types/review';
import { ConfirmDeleteDialog } from './ConfirmDeleteDialog';
import { ReviewTypeFormDialog } from './ReviewTypeFormDialog';
import { ReviewTypesList } from './ReviewTypesList';

export function ReviewTypesPage() {
  const { t } = useI18n(['review', 'common']);
  const deleteType = useDeleteReviewType();

  const [formOpen, setFormOpen] = useState(false);
  const [editing, setEditing] = useState<ReviewType | null>(null);
  const [deleting, setDeleting] = useState<ReviewType | null>(null);

  const openCreate = useCallback(() => {
    setEditing(null);
    setFormOpen(true);
  }, []);

  const openEdit = useCallback((reviewType: ReviewType) => {
    setEditing(reviewType);
    setFormOpen(true);
  }, []);

  const closeForm = useCallback(() => {
    setFormOpen(false);
    setEditing(null);
  }, []);

  const confirmDelete = useCallback(() => {
    if (!deleting) return;
    deleteType.mutate(deleting.typeId, {
      onSuccess: () => {
        toast.success(t('ADMIN.TYPES.TOAST.DELETED'));
        setDeleting(null);
      },
      onError: (error) => {
        logger.error('[ReviewTypesPage] Delete failed', { error });
        toast.error(t('ADMIN.TYPES.TOAST.DELETE_FAILED'));
        setDeleting(null);
      },
    });
  }, [deleting, deleteType, t]);

  return (
    <QueryErrorResetBoundary>
      {({ reset }) => (
        <FeatureErrorBoundary feature="ReviewTypes" onReset={reset}>
          <div className="mx-auto max-w-screen-2xl space-y-6 px-6 py-6">
            <Surface variant="panel">
              <Surface.Header>
                <div className="flex items-center justify-between">
                  <div>
                    <h1 className="text-2xl font-semibold text-[var(--color-text)]">
                      {t('ADMIN.TYPES.TITLE')}
                    </h1>
                    <p className="mt-1 text-sm text-[var(--color-text-secondary)]">
                      {t('ADMIN.TYPES.SUBTITLE')}
                    </p>
                  </div>
                  <Button variant="primary" size="sm" onPress={openCreate}>
                    <Plus className="mr-1 h-4 w-4" aria-hidden="true" />
                    {t('ADMIN.TYPES.CREATE')}
                  </Button>
                </div>
              </Surface.Header>
              <Surface.Body>
                <ReviewTypesList onEdit={openEdit} onDelete={setDeleting} />
              </Surface.Body>
            </Surface>
          </div>

          <ReviewTypeFormDialog isOpen={formOpen} onClose={closeForm} reviewType={editing} />

          <ConfirmDeleteDialog
            isOpen={!!deleting}
            onClose={() => setDeleting(null)}
            onConfirm={confirmDelete}
            title={t('ADMIN.TYPES.DELETE_TITLE')}
            message={t('ADMIN.TYPES.DELETE_MESSAGE', { name: deleting?.name ?? '' })}
            isPending={deleteType.isPending}
          />
        </FeatureErrorBoundary>
      )}
    </QueryErrorResetBoundary>
  );
}
