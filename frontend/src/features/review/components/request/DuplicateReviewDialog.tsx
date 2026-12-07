/**
 * DuplicateReviewDialog — the duplicate-review 409 flow.
 *
 * Surfaced when `POST reviews` returns 409 `DUPLICATE_REVIEW`. Lists the
 * existing active reviews (IDs + their segment specs) so the requester can
 * judge whether this is truly a duplicate, then offers "Create anyway"
 * (resubmits with `allowDuplicate: true`) or "Cancel".
 *
 * The shared error handler forwards the 409 `details` payload; when a proxy
 * strips it we still show a generic message — the retry path works regardless.
 */

import { describeExtent } from '@/features/asset-bin/utils/toBinItem';
import { useI18n } from '@/i18n';
import { Badge, Button, Dialog } from '@/shared/components/ui/primitives';
import type { DuplicateReviewDetails } from '../../types/review';

export interface DuplicateReviewDialogProps {
  isOpen: boolean;
  onClose: () => void;
  /** Resubmit the same input with `allowDuplicate: true`. */
  onCreateAnyway: () => void;
  details?: DuplicateReviewDetails | null;
  isPending?: boolean;
}

export function DuplicateReviewDialog({
  isOpen,
  onClose,
  onCreateAnyway,
  details,
  isPending = false,
}: DuplicateReviewDialogProps) {
  const { t } = useI18n(['review', 'common']);

  const existing = details?.existing ?? [];
  const reviewIds = details?.reviewIds ?? existing.map((entry) => entry.reviewId);

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="md" aria-label={t('REQUEST.DUPLICATE.TITLE')}>
      <h2 className="text-lg font-semibold text-[var(--color-text)]">
        {t('REQUEST.DUPLICATE.TITLE')}
      </h2>
      <p className="mt-2 text-sm text-[var(--color-text-secondary)]">
        {t('REQUEST.DUPLICATE.BODY')}
      </p>

      {reviewIds.length > 0 ? (
        <ul className="mt-3 space-y-2" data-testid="duplicate-existing-list">
          {existing.length > 0
            ? existing.map((entry) => (
                <li
                  key={entry.reviewId}
                  className="rounded-lg border border-border bg-surface/60 p-2 text-sm"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="truncate font-mono text-xs text-[var(--color-text)]">
                      {entry.reviewId}
                    </span>
                    {entry.status && (
                      <Badge variant="default">
                        {t(`STATUS.${entry.status.toUpperCase()}` as const)}
                      </Badge>
                    )}
                  </div>
                  {entry.subjects && entry.subjects.length > 0 && (
                    <p className="mt-1 text-xs text-[var(--color-text-secondary)]">
                      {t('REQUEST.DUPLICATE.SEGMENTS', {
                        labels: entry.subjects
                          .map((seg) => seg.label || describeExtent(seg.ref.extent))
                          .join(', '),
                      })}
                    </p>
                  )}
                </li>
              ))
            : reviewIds.map((id) => (
                <li
                  key={id}
                  className="rounded-lg border border-border bg-surface/60 p-2 font-mono text-xs text-[var(--color-text)]"
                >
                  {id}
                </li>
              ))}
        </ul>
      ) : (
        <p className="mt-3 text-sm text-[var(--color-text-secondary)]">
          {t('REQUEST.DUPLICATE.NO_DETAILS')}
        </p>
      )}

      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" onPress={onClose}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button variant="primary" onPress={onCreateAnyway} isDisabled={isPending}>
          {t('REQUEST.DUPLICATE.CREATE_ANYWAY')}
        </Button>
      </div>
    </Dialog>
  );
}
