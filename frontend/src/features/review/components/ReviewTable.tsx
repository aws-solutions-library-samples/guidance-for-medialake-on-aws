/**
 * ReviewTable — built on the shared data-grid (`@/shared/components/ui/data-grid`).
 *
 * Renders API-backed reviews. Server owns ordering so the grid does
 * not re-sort. Columns + cell rendering (incl. per-segment decision chips) live
 * in `review-columns`; opening a review is wired as an inline row action.
 */

import { useMemo } from 'react';
import { Eye } from 'lucide-react';
import { DataGrid, useDataGrid, type RowAction } from '@/shared/components/ui/data-grid';
import { useI18n } from '@/i18n';
import type { Review } from '../types/review';
import { useUserLabels } from '@/shared/hooks/useUserLabels';
import { buildReviewColumns, type ReviewRow } from './review-columns';

interface ReviewTableProps {
  reviews: Review[];
  onView: (review: Review) => void;
}

export function ReviewTable({ reviews, onView }: ReviewTableProps) {
  const { t, i18n } = useI18n('review');
  const { resolveUser } = useUserLabels();

  // Resolve people labels INTO the row data (not just cell closures):
  // the grid re-renders on data identity changes, so labels that arrive after
  // first paint are guaranteed to show up.
  const rows = useMemo<ReviewRow[]>(
    () =>
      reviews.map((r) => ({
        ...r,
        // An unassigned review waits in its queue for a member to claim it.
        assigneesLabel:
          r.assignees.length === 0
            ? t('TABLE.WAITING_IN_QUEUE')
            : r.assignees.map((id) => resolveUser(id)).join(', '),
      })),
    [reviews, resolveUser, t]
  );

  const columns = useMemo(() => buildReviewColumns(t, i18n.language), [t, i18n.language]);

  const rowActions = useMemo<RowAction<ReviewRow>[]>(
    () => [
      { id: 'view', label: t('TABLE.VIEW_DETAILS'), icon: <Eye size={16} />, onAction: onView },
    ],
    [t, onView]
  );

  const grid = useDataGrid<ReviewRow>({
    gridId: 'review.list',
    columns,
    getRowId: (r) => r.reviewId,
    data: rows,
    rowActions,
    // Clicking (or pressing Enter on) a row opens the review; the eye-icon action stays as an
    // explicit control. The icon alone was the only way in, which reviewers did not find.
    onRowClick: onView,
    'aria-label': t('TABLE.ARIA_LABEL'),
  });

  return <DataGrid controller={grid} />;
}
