/**
 * ClaimBar — who is working on this review, and the claim controls.
 *
 * A review waiting in its queue can be claimed by a member; the claim makes them its sole
 * assignee for the queue's lease. While the holder has the review open, the bar renews
 * the claim every two minutes (the shortest lease is five), so a reviewer who is reading
 * does not lose the review mid-thought; closing the page lets the claim lapse on its own.
 * Every other write the holder makes renews it server-side too.
 */

import { useEffect, useRef } from 'react';
import { Hand, LogOut, TriangleAlert } from 'lucide-react';
import { Button, toast } from '@/shared/components/ui/primitives';
import { useAuthUser } from '@/features/auth';
import { useI18n } from '@/i18n';
import { useClaimReview, useReleaseReview, useReviewQueues } from '../../api';
import { useCapabilityReason } from '../../hooks/useCapabilityReason';
import { useUserLabels } from '@/shared/hooks/useUserLabels';
import type { Review } from '../../types/review';
import { CLAIM_HEARTBEAT_MS, claimIsLive } from '../../utils/queues';
import { Gated } from './Gated';

interface ClaimBarProps {
  review: Review;
  /** Read-only workspace (closed review): no controls, no heartbeat. */
  frozen?: boolean;
}

export function ClaimBar({ review, frozen = false }: ClaimBarProps) {
  const { t, i18n } = useI18n('review');
  const authUser = useAuthUser();
  const me = authUser?.id ?? '';
  const claim = useClaimReview();
  const release = useReleaseReview();
  const { resolveUser } = useUserLabels();
  const reasonText = useCapabilityReason();
  // Non-members cannot list the queue; its id is the fallback label.
  const { data: queues } = useReviewQueues();
  const queueName = queues?.find((q) => q.queueId === review.queueId)?.name ?? review.queueId;

  const live = claimIsLive(review);
  const mine = live && review.claim?.userId === me;
  const until = review.claim
    ? new Date(review.claim.expiresAt).toLocaleTimeString(i18n.language, {
        hour: '2-digit',
        minute: '2-digit',
      })
    : '';

  // Heartbeat: renew my claim while the page is open and visible.
  const renew = useRef(claim.mutate);
  useEffect(() => {
    renew.current = claim.mutate;
  });
  useEffect(() => {
    if (!mine || frozen) return undefined;
    const timer = window.setInterval(() => {
      if (document.visibilityState !== 'visible') return;
      renew.current(review.reviewId, {
        onError: () => toast.error(t('CLAIM.LOST')),
      });
    }, CLAIM_HEARTBEAT_MS);
    return () => window.clearInterval(timer);
  }, [mine, frozen, review.reviewId, t]);

  const takeIt = () =>
    claim.mutate(review.reviewId, {
      onSuccess: () => toast.success(t('CLAIM.CLAIMED')),
      // 409 CLAIM_TAKEN: someone else got there first.
      onError: (err) =>
        toast.error(
          t((err as { status?: number }).status === 409 ? 'CLAIM.TAKEN' : 'CLAIM.CLAIM_FAILED')
        ),
    });
  const giveBack = () =>
    release.mutate(review.reviewId, {
      onSuccess: () => toast.success(t('CLAIM.RELEASED')),
      onError: () => toast.error(t('CLAIM.RELEASE_FAILED')),
    });

  let message: string | null = null;
  if (mine) message = t('CLAIM.YOURS', { time: until });
  else if (live)
    message = t('CLAIM.OTHERS', { name: resolveUser(review.claim?.userId), time: until });
  else if (review.unassigned) message = t('CLAIM.WAITING', { queue: queueName });

  if (!message && !review.needsStaffing) return null;

  const claimCap = review.viewer?.claim;
  const releaseCap = review.viewer?.release;
  return (
    <div
      className="flex flex-wrap items-center gap-3 border-b border-border bg-[var(--surface-bg-hover)] px-4 py-2 text-sm"
      role="status"
      data-testid="claim-bar"
    >
      {review.needsStaffing && (
        <span className="inline-flex items-center gap-1.5 text-warning">
          <TriangleAlert size={14} aria-hidden="true" />
          {t('CLAIM.NEEDS_STAFFING', { queue: queueName })}
        </span>
      )}
      {message && <span className="text-text">{message}</span>}
      {!frozen && review.unassigned && !live && (
        <Gated reason={reasonText(claimCap)}>
          <Button
            variant="primary"
            size="sm"
            onPress={takeIt}
            isDisabled={claim.isPending || claimCap?.allowed === false}
          >
            <Hand size={14} />
            {t('CLAIM.CLAIM')}
          </Button>
        </Gated>
      )}
      {!frozen && mine && (
        <Gated reason={reasonText(releaseCap)}>
          <Button
            variant="ghost"
            size="sm"
            onPress={giveBack}
            isDisabled={release.isPending || releaseCap?.allowed === false}
          >
            <LogOut size={14} />
            {t('CLAIM.RELEASE')}
          </Button>
        </Gated>
      )}
    </div>
  );
}
