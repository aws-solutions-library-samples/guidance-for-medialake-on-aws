/**
 * ReviewQueuesPage — queue management.
 *
 * List + settings form + members + delete-confirm. Gated behind `reviews:admin` at the
 * route. System queues (General, Identity) cannot be deleted; a custom queue can be
 * deleted only once it holds no open reviews (409 QUEUE_NOT_EMPTY otherwise).
 */

import { useCallback, useState } from 'react';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { Plus } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Surface, toast } from '@/shared/components/ui/primitives';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { logger } from '@/utils/logger';
import { useDeleteReviewQueue } from '../../api';
import type { ReviewQueue } from '../../types/review';
import { ConfirmDeleteDialog } from './ConfirmDeleteDialog';
import { QueueFormDialog } from './QueueFormDialog';
import { QueueMembersDialog } from './QueueMembersDialog';
import { ReviewQueuesList } from './ReviewQueuesList';

export function ReviewQueuesPage() {
  const { t } = useI18n(['review', 'common']);
  const deleteQueue = useDeleteReviewQueue();

  const [formOpen, setFormOpen] = useState(false);
  const [editing, setEditing] = useState<ReviewQueue | null>(null);
  const [deleting, setDeleting] = useState<ReviewQueue | null>(null);
  const [staffing, setStaffing] = useState<ReviewQueue | null>(null);

  const openCreate = useCallback(() => {
    setEditing(null);
    setFormOpen(true);
  }, []);

  const openEdit = useCallback((queue: ReviewQueue) => {
    setEditing(queue);
    setFormOpen(true);
  }, []);

  const closeForm = useCallback(() => {
    setFormOpen(false);
    setEditing(null);
  }, []);

  const confirmDelete = useCallback(() => {
    if (!deleting) return;
    deleteQueue.mutate(
      { queueId: deleting.queueId, expectedVersion: deleting.version },
      {
        onSuccess: () => {
          toast.success(t('ADMIN.QUEUES.TOAST.DELETED'));
          setDeleting(null);
        },
        onError: (error) => {
          logger.error('[ReviewQueuesPage] Delete failed', { error });
          toast.error(
            t(
              (error.code as string) === 'QUEUE_NOT_EMPTY'
                ? 'ADMIN.QUEUES.TOAST.NOT_EMPTY'
                : 'ADMIN.QUEUES.TOAST.DELETE_FAILED'
            )
          );
          setDeleting(null);
        },
      }
    );
  }, [deleting, deleteQueue, t]);

  return (
    <QueryErrorResetBoundary>
      {({ reset }) => (
        <FeatureErrorBoundary feature="ReviewQueues" onReset={reset}>
          <div className="mx-auto max-w-screen-2xl space-y-6 px-6 py-6">
            <Surface variant="panel">
              <Surface.Header>
                <div className="flex items-center justify-between">
                  <div>
                    <h1 className="text-2xl font-semibold text-[var(--color-text)]">
                      {t('ADMIN.QUEUES.TITLE')}
                    </h1>
                    <p className="mt-1 text-sm text-[var(--color-text-secondary)]">
                      {t('ADMIN.QUEUES.SUBTITLE')}
                    </p>
                  </div>
                  <Button variant="primary" size="sm" onPress={openCreate}>
                    <Plus className="mr-1 h-4 w-4" aria-hidden="true" />
                    {t('ADMIN.QUEUES.CREATE')}
                  </Button>
                </div>
              </Surface.Header>
              <Surface.Body>
                <ReviewQueuesList
                  onEdit={openEdit}
                  onMembers={setStaffing}
                  onDelete={setDeleting}
                />
              </Surface.Body>
            </Surface>
          </div>

          <QueueFormDialog isOpen={formOpen} onClose={closeForm} queue={editing} />
          <QueueMembersDialog queue={staffing} onClose={() => setStaffing(null)} />

          <ConfirmDeleteDialog
            isOpen={!!deleting}
            onClose={() => setDeleting(null)}
            onConfirm={confirmDelete}
            title={t('ADMIN.QUEUES.DELETE_TITLE')}
            message={t('ADMIN.QUEUES.DELETE_MESSAGE', { name: deleting?.name ?? '' })}
            isPending={deleteQueue.isPending}
          />
        </FeatureErrorBoundary>
      )}
    </QueryErrorResetBoundary>
  );
}
