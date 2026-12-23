/**
 * ReviewDetailRoute — the full-screen review workspace.
 *
 * Fetches the review by id and renders the {@link WorkspaceShell}: asset viewer,
 * annotation layer, segment rail, panels, and the decision flow. Loading /
 * empty / error states are handled here; the shell assumes a loaded review.
 */

import { useEffect } from 'react';
import { Navigate, useNavigate } from '@tanstack/react-router';
import { Button, Spinner, Surface } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useReviewDetail } from './hooks/useReviewDetail';
import { WorkspaceShell } from './components/workspace';
import { useWorkspaceActions } from './stores/workspaceStore';
import { reviewScreenOf } from './utils/identity-screen';

interface ReviewDetailRouteProps {
  reviewId: string;
}

export function ReviewDetailRoute({ reviewId }: ReviewDetailRouteProps) {
  const { t } = useI18n('review');
  const navigate = useNavigate();
  const { data: review, isLoading, isError, error } = useReviewDetail(reviewId);
  const actions = useWorkspaceActions();

  // Reset ephemeral workspace state when switching between reviews.
  useEffect(() => {
    actions.reset();
    return () => actions.reset();
  }, [reviewId, actions]);

  if (isLoading) {
    return (
      <div className="flex items-center justify-center py-16" role="status" aria-live="polite">
        <Spinner size="lg" />
        <span className="sr-only">{t('DETAIL.LOADING')}</span>
      </div>
    );
  }

  if (isError || !review) {
    // A 403 means the review exists but this account may not open it. Saying "not found"
    // left the person unable to tell a wrong link from a missing permission.
    const forbidden = (error as { status?: number } | null)?.status === 403;
    const key = forbidden ? 'DETAIL.NO_ACCESS' : 'DETAIL.NOT_FOUND';
    return (
      <Surface variant="card" className="mx-auto max-w-xl space-y-3 p-8 text-center">
        <h2 className="text-lg font-semibold text-text">{t(`${key}_TITLE`)}</h2>
        <p className="text-sm text-text-secondary">{t(`${key}_BODY`)}</p>
        <Button variant="primary" onPress={() => navigate({ to: '/review' })}>
          {t('DETAIL.BACK_TO_LIST')}
        </Button>
      </Surface>
    );
  }

  // An identity question has its own screen: it asks about people and has no asset to
  // play, so the asset workspace is the wrong place for it.
  if (reviewScreenOf(review) === 'identity') {
    return <Navigate to="/review/identity" search={{ item: review.reviewId }} replace />;
  }

  return <WorkspaceShell review={review} />;
}
