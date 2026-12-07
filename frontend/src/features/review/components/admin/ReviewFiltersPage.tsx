/**
 * ReviewFiltersPage — saved filters.
 *
 * Every reader manages their own private filters here; admins also manage shared ones.
 * System filters (My Reviews, All Reviews) are listed read-only. A filter only lists
 * reviews the reader can already see, so sharing one never widens access.
 */

import { useCallback, useState } from 'react';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { Pencil, Plus, Trash2 } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Badge, Button, Spinner, Surface, toast } from '@/shared/components/ui/primitives';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { logger } from '@/utils/logger';
import { useDeleteReviewFilter, useReviewFiltersList } from '../../api';
import type { ReviewFilter } from '../../types/review';
import { ConfirmDeleteDialog } from './ConfirmDeleteDialog';
import { FilterFormDialog } from './FilterFormDialog';

export function ReviewFiltersPage() {
  const { t } = useI18n(['review', 'common']);
  const { data, isLoading, error } = useReviewFiltersList();
  const deleteFilter = useDeleteReviewFilter();

  const [formOpen, setFormOpen] = useState(false);
  const [editing, setEditing] = useState<ReviewFilter | null>(null);
  const [deleting, setDeleting] = useState<ReviewFilter | null>(null);

  const openCreate = useCallback(() => {
    setEditing(null);
    setFormOpen(true);
  }, []);

  const confirmDelete = useCallback(() => {
    if (!deleting) return;
    deleteFilter.mutate(deleting.filterId, {
      onSuccess: () => {
        toast.success(t('ADMIN.FILTERS.TOAST.DELETED'));
        setDeleting(null);
      },
      onError: (err) => {
        logger.error('[ReviewFiltersPage] Delete failed', { error: err });
        toast.error(t('ADMIN.FILTERS.TOAST.DELETE_FAILED'));
        setDeleting(null);
      },
    });
  }, [deleting, deleteFilter, t]);

  const filters = data ?? [];
  return (
    <QueryErrorResetBoundary>
      {({ reset }) => (
        <FeatureErrorBoundary feature="ReviewFilters" onReset={reset}>
          <div className="mx-auto max-w-screen-2xl space-y-6 px-6 py-6">
            <Surface variant="panel">
              <Surface.Header>
                <div className="flex items-center justify-between">
                  <div>
                    <h1 className="text-2xl font-semibold text-[var(--color-text)]">
                      {t('ADMIN.FILTERS.TITLE')}
                    </h1>
                    <p className="mt-1 text-sm text-[var(--color-text-secondary)]">
                      {t('ADMIN.FILTERS.SUBTITLE')}
                    </p>
                  </div>
                  <Button variant="primary" size="sm" onPress={openCreate}>
                    <Plus className="mr-1 h-4 w-4" aria-hidden="true" />
                    {t('ADMIN.FILTERS.CREATE')}
                  </Button>
                </div>
              </Surface.Header>
              <Surface.Body>
                {isLoading ? (
                  <div className="flex items-center justify-center py-24">
                    <Spinner size="lg" label={t('common:ACCESSIBILITY.LOADING')} />
                  </div>
                ) : error ? (
                  <div className="py-12 text-center text-danger">
                    {t('ADMIN.FILTERS.LOAD_FAILED')}
                  </div>
                ) : (
                  <div className="space-y-3" data-testid="review-filters-list">
                    {filters.map((flt) => (
                      <Surface key={flt.filterId} variant="card">
                        <Surface.Body>
                          <div className="flex items-center justify-between gap-4">
                            <div className="min-w-0">
                              <div className="flex items-center gap-2">
                                <h3 className="truncate font-medium text-[var(--color-text)]">
                                  {flt.name}
                                </h3>
                                {flt.isSystem ? (
                                  <Badge variant="primary">{t('ADMIN.QUEUES.SYSTEM_BADGE')}</Badge>
                                ) : (
                                  <Badge variant="default">
                                    {t(
                                      flt.visibility === 'shared'
                                        ? 'ADMIN.FILTERS.FORM.SHARED'
                                        : 'ADMIN.FILTERS.FORM.PRIVATE'
                                    )}
                                  </Badge>
                                )}
                              </div>
                              {flt.description && (
                                <p className="mt-0.5 truncate text-sm text-[var(--color-text-secondary)]">
                                  {flt.description}
                                </p>
                              )}
                            </div>
                            {flt.editable && (
                              <div className="flex shrink-0 items-center gap-2">
                                <Button
                                  variant="ghost"
                                  size="sm"
                                  aria-label={t('common:ACTIONS.EDIT')}
                                  onPress={() => {
                                    setEditing(flt);
                                    setFormOpen(true);
                                  }}
                                >
                                  <Pencil className="h-4 w-4" aria-hidden="true" />
                                </Button>
                                <Button
                                  variant="ghost"
                                  size="sm"
                                  aria-label={t('common:ACTIONS.DELETE')}
                                  onPress={() => setDeleting(flt)}
                                >
                                  <Trash2 className="h-4 w-4 text-danger" aria-hidden="true" />
                                </Button>
                              </div>
                            )}
                          </div>
                        </Surface.Body>
                      </Surface>
                    ))}
                  </div>
                )}
              </Surface.Body>
            </Surface>
          </div>

          <FilterFormDialog
            isOpen={formOpen}
            onClose={() => {
              setFormOpen(false);
              setEditing(null);
            }}
            filter={editing}
          />
          <ConfirmDeleteDialog
            isOpen={!!deleting}
            onClose={() => setDeleting(null)}
            onConfirm={confirmDelete}
            title={t('ADMIN.FILTERS.DELETE_TITLE')}
            message={t('ADMIN.FILTERS.DELETE_MESSAGE', { name: deleting?.name ?? '' })}
            isPending={deleteFilter.isPending}
          />
        </FeatureErrorBoundary>
      )}
    </QueryErrorResetBoundary>
  );
}
