/**
 * IdentityProposalCard — one item of the person identity queue.
 *
 * Shows the kind, the two sides (a person by name, a voice cluster as "Speaker N", a face
 * cluster as "Face N"), the score, where the evidence is, and why a closed item closed.
 * An open item carries its decision form; a retry item shows the apply error first.
 */

import { Link } from '@tanstack/react-router';
import { useI18n } from '@/i18n';
import { useEntity } from '@/features/entities/api';
import { Badge, Surface } from '@/shared/components/ui/primitives';
import type { IdentityProposalSubject, Review } from '../../types/review';
import { isTerminalStatus } from '../../utils/decision-logic';
import { clusterNumber, proposalKindLabelKey, proposalPayload } from '../../utils/identity-logic';
import { IdentityEvidenceStrip } from './IdentityEvidenceStrip';
import { IdentityProposalDecision } from './IdentityProposalDecision';

function PersonName({ entityId, name }: { entityId: string; name?: string | null }) {
  // A face proposal's person sides carry only the id (the registry writes no name), so
  // the card reads the person's current name; the id shows only while it loads or if the
  // person is gone.
  const { data } = useEntity(name ? null : entityId);
  return <>{name || data?.name || entityId}</>;
}

function SubjectLabel({ subject }: { subject: IdentityProposalSubject }) {
  const { t } = useI18n('review');
  if (subject.clusterId) {
    const number = clusterNumber(subject.clusterId);
    const key = subject.clusterId.startsWith('fc_')
      ? 'IDENTITY_QUEUE.FACE_CLUSTER_LABEL'
      : 'IDENTITY_QUEUE.VOICE_CLUSTER_LABEL';
    return <span>{number ? t(key, { number }) : subject.clusterId}</span>;
  }
  if (subject.entityId) {
    return (
      <Link
        to="/metadata/entities/$entityId"
        params={{ entityId: subject.entityId }}
        className="font-medium text-[var(--color-primary)] hover:underline"
      >
        <PersonName entityId={subject.entityId} name={subject.name} />
      </Link>
    );
  }
  return <span>{subject.name ?? subject.role}</span>;
}

export function IdentityProposalCard({
  review,
  showDecision = true,
}: {
  review: Review;
  /** False where the decision form is rendered elsewhere (the workspace's decision slot). */
  showDecision?: boolean;
}) {
  const { t } = useI18n('review');
  const payload = proposalPayload(review);
  if (!payload) return null;
  const closed = isTerminalStatus(review.status);
  const closedElsewhere =
    review.status === 'cancelled' && payload.outcome && payload.outcome !== 'proposal_gone';

  return (
    <Surface variant="card" className="space-y-3 p-4">
      <div className="flex flex-wrap items-center gap-2">
        <Badge variant="primary">{t(proposalKindLabelKey(payload.proposalKind))}</Badge>
        {payload.score != null ? (
          <span className="text-xs tabular-nums text-text-secondary">
            {t('IDENTITY_QUEUE.SCORE', { score: payload.score.toFixed(1) })}
          </span>
        ) : null}
        {closed ? <Badge>{t(`STATUS.${review.status.toUpperCase()}`)}</Badge> : null}
      </div>

      <div className="flex flex-wrap items-center gap-2 text-sm text-text-primary">
        {payload.subjects.map((subject, index) => (
          <span key={`${subject.role}-${index}`} className="flex items-center gap-2">
            {index > 0 ? <span className="text-text-secondary">·</span> : null}
            <SubjectLabel subject={subject} />
          </span>
        ))}
      </div>

      <IdentityEvidenceStrip evidence={payload.evidence} kind={payload.proposalKind} />

      {payload.proposalKind === 'name.variant' && payload.context ? (
        <p className="text-xs text-text-secondary">
          {t('IDENTITY_QUEUE.ASSET_COUNT', {
            a: String(payload.context.aAssetCount ?? 0),
            b: String(payload.context.bAssetCount ?? 0),
          })}
        </p>
      ) : null}

      {payload.applyError === 'proposal_gone' ? (
        <p className="text-xs text-text-secondary">{t('IDENTITY_QUEUE.PROPOSAL_GONE')}</p>
      ) : payload.applyError ? (
        <Badge variant="warning">
          {t('IDENTITY_QUEUE.APPLY_FAILED', { reason: payload.applyError })}
        </Badge>
      ) : null}
      {closedElsewhere ? (
        <p className="text-xs text-text-secondary">{t('IDENTITY_QUEUE.DECIDED_ELSEWHERE')}</p>
      ) : null}

      {closed || !showDecision ? null : (
        <IdentityProposalDecision reviewId={review.reviewId} payload={payload} />
      )}
    </Surface>
  );
}
