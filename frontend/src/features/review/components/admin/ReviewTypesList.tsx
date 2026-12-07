/**
 * ReviewTypesList — the review-type admin table.
 *
 * Renders each type as a Surface card with active/system badges. Built-in
 * (`isSystem`) types expose Edit only (which is deactivate-only) — never Delete
 * Custom types expose Edit + Delete (soft delete). Handles loading /
 * error / empty states.
 */

import { useMemo } from 'react';
import { Pencil, Trash2 } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Badge, Button, Spinner, Surface } from '@/shared/components/ui/primitives';
import { useReviewTypes } from '../../api';
import type { ReviewType } from '../../types/review';

export interface ReviewTypesListProps {
  onEdit: (reviewType: ReviewType) => void;
  onDelete: (reviewType: ReviewType) => void;
}

export function ReviewTypesList({ onEdit, onDelete }: ReviewTypesListProps) {
  const { t } = useI18n(['review', 'common']);
  const { data, isLoading, error } = useReviewTypes();

  const types = useMemo(() => data ?? [], [data]);

  if (isLoading) {
    return (
      <div className="flex items-center justify-center py-24">
        <Spinner size="lg" label={t('common:ACCESSIBILITY.LOADING')} />
      </div>
    );
  }

  if (error) {
    return <div className="py-12 text-center text-danger">{t('ADMIN.TYPES.LOAD_FAILED')}</div>;
  }

  if (types.length === 0) {
    return (
      <div className="py-16 text-center">
        <p className="text-lg font-medium text-[var(--color-text)]">{t('ADMIN.TYPES.TITLE')}</p>
        <p className="mt-1 text-sm text-[var(--color-text-secondary)]">{t('ADMIN.TYPES.EMPTY')}</p>
      </div>
    );
  }

  return (
    <div className="space-y-3" data-testid="review-types-list">
      {types.map((reviewType) => (
        <Surface key={reviewType.typeId} variant="card">
          <Surface.Body>
            <div className="flex items-center justify-between gap-4">
              <div className="min-w-0">
                <div className="flex items-center gap-2">
                  <h3 className="truncate font-medium text-[var(--color-text)]">
                    {reviewType.name}
                  </h3>
                  {reviewType.isSystem && (
                    <Badge variant="primary">{t('ADMIN.TYPES.SYSTEM_BADGE')}</Badge>
                  )}
                  <Badge variant={reviewType.isActive ? 'success' : 'default'}>
                    {reviewType.isActive
                      ? t('ADMIN.TYPES.ACTIVE_BADGE')
                      : t('ADMIN.TYPES.INACTIVE_BADGE')}
                  </Badge>
                </div>
                {reviewType.description && (
                  <p className="mt-0.5 truncate text-sm text-[var(--color-text-secondary)]">
                    {reviewType.description}
                  </p>
                )}
              </div>

              <div className="flex shrink-0 items-center gap-2">
                <Button
                  variant="ghost"
                  size="sm"
                  aria-label={t('common:ACTIONS.EDIT')}
                  onPress={() => onEdit(reviewType)}
                >
                  <Pencil className="h-4 w-4" aria-hidden="true" />
                </Button>
                {!reviewType.isSystem && (
                  <Button
                    variant="ghost"
                    size="sm"
                    aria-label={t('common:ACTIONS.DELETE')}
                    onPress={() => onDelete(reviewType)}
                  >
                    <Trash2 className="h-4 w-4 text-danger" aria-hidden="true" />
                  </Button>
                )}
              </div>
            </div>
          </Surface.Body>
        </Surface>
      ))}
    </div>
  );
}
