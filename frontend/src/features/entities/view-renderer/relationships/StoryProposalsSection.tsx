/**
 * `relationship-list` with `renderer: 'proposals'` — the stories that may be this one.
 *
 * `possibly-same-story` points from the newer story to the older (decision S12), so a
 * story's proposals are on BOTH sides: two reads, one per direction (as the sequence
 * strip does), merged and deduped by counterpart with the newest row kept. Each row shows
 * the other story's name and status, the translated reason, the similarity when the
 * proposal carries one, "Open" (the other story's page) and "Dismiss", which deletes the
 * proposal from its source side after the shared confirm dialog. A proposal never merges
 * anything; dismissing one leaves both stories as they are.
 */

import { useQueryClient } from '@tanstack/react-query';
import { useI18n } from '@/i18n';
import { ApiError } from '@/shared/api';
import { confirm } from '@/shared/components/feedback';
import { Button, toast } from '@/shared/components/ui/primitives';
import { useDeleteRelationship, type RelationshipSectionRow } from '../../api';
import { AnalysisStatusBadge } from '../../components/AnalysisStatusBadge';
import { readAnalysisStatus } from '../../model/analysisStatus';
import type { ViewComponentProps } from '../componentContract';
import { SectionErrorState } from '../ViewSection';
import {
  CounterpartLink,
  RelationshipEmpty,
  RelationshipFooter,
  RelationshipPending,
  RelationshipUnbound,
} from './RelationshipChrome';
import {
  counterpartTitle,
  relationshipPreviewSize,
  relationshipSectionHeading,
} from './relationshipSectionModel';
import {
  dedupeProposals,
  proposalReason,
  proposalScorePercent,
  proposalSourceEntityId,
  type ProposalReason,
} from './storySectionModel';
import { useRelationshipSection } from './useRelationshipSection';

function ReasonText({ reason }: { reason: ProposalReason | null }) {
  const { t } = useI18n('entities');
  switch (reason) {
    case 'ASSIGNMENT_DISAGREEMENT':
      return <>{t('STORY.PROPOSAL.REASON.ASSIGNMENT_DISAGREEMENT')}</>;
    case 'POSSIBLE_CONTINUATION':
      return <>{t('STORY.PROPOSAL.REASON.POSSIBLE_CONTINUATION')}</>;
    case 'CROSS_SOURCE':
      return <>{t('STORY.PROPOSAL.REASON.CROSS_SOURCE')}</>;
    case 'RESUMED_AFTER_IDLE':
      return <>{t('STORY.PROPOSAL.REASON.RESUMED_AFTER_IDLE')}</>;
    default:
      return null;
  }
}

function ProposalRow({ row, entityId }: { row: RelationshipSectionRow; entityId: string }) {
  const { t } = useI18n(['entities', 'common']);
  const queryClient = useQueryClient();
  // Deleted from the edge's SOURCE: the route is source-side.
  const deleteRelationship = useDeleteRelationship(proposalSourceEntityId(row, entityId));
  const reason = proposalReason(row);
  const score = proposalScorePercent(row);
  const untitled = t('VIEW_RENDERER.UNTITLED_ENTITY');

  const dismiss = async () => {
    const confirmed = await confirm({
      title: t('STORY.PROPOSAL.DISMISS'),
      message: t('STORY.PROPOSAL.DISMISS_CONFIRM'),
      tone: 'danger',
      confirmLabel: t('STORY.PROPOSAL.DISMISS'),
    });
    if (!confirmed) return;
    deleteRelationship.mutate(row.relationshipId, {
      // The page's section reads are keyed on the PAGE entity, which the hook's own
      // invalidation (the source's keys) does not reach for an incoming row.
      onSuccess: () =>
        void queryClient.invalidateQueries({
          queryKey: ['entities', entityId, 'sections', 'relationships'],
        }),
      onError: (error) =>
        toast.error(
          ApiError.isApiError(error) && error.status === 403
            ? t('common:ERRORS.FORBIDDEN')
            : t('RELATIONSHIPS.UNLINK_ERROR')
        ),
    });
  };

  return (
    <li
      className="flex min-w-0 items-center gap-2 px-1 py-1.5"
      data-testid={`story-proposal-${row.relationshipId}`}
    >
      <div className="min-w-0 flex-1 space-y-0.5">
        <div className="flex min-w-0 items-center gap-1.5">
          <span className="min-w-0 truncate text-[12.5px] font-semibold text-text">
            {counterpartTitle(row, untitled)}
          </span>
          <AnalysisStatusBadge
            info={readAnalysisStatus(row.counterpart)}
            data-testid={`story-proposal-status-${row.relationshipId}`}
          />
          {score !== null ? (
            <span
              className="shrink-0 font-mono text-micro-1 text-text-secondary"
              data-testid={`story-proposal-score-${row.relationshipId}`}
            >
              {t('STORY.PROPOSAL.SCORE', { score })}
            </span>
          ) : null}
        </div>
        {reason !== null ? (
          <p className="text-[11.5px] text-text-secondary">
            <ReasonText reason={reason} />
          </p>
        ) : null}
      </div>
      <CounterpartLink
        entityId={entityId}
        row={row}
        via="story-proposal"
        testId={`story-proposal-open-${row.relationshipId}`}
        className="shrink-0 rounded px-1.5 py-0.5 text-micro-1 font-semibold text-accent hover:underline"
      >
        {t('STORY.PROPOSAL.OPEN')}
      </CounterpartLink>
      <Button
        variant="ghost"
        size="sm"
        onPress={() => void dismiss()}
        isDisabled={deleteRelationship.isPending}
        data-testid={`story-proposal-dismiss-${row.relationshipId}`}
        className="h-7 min-w-0 px-2 text-micro-1"
      >
        {t('STORY.PROPOSAL.DISMISS')}
      </Button>
    </li>
  );
}

export function StoryProposalsSection({ section, entityId, entity, summary }: ViewComponentProps) {
  const { t } = useI18n('entities');
  const previewSize = relationshipPreviewSize(section, 'proposals');
  const incoming = useRelationshipSection({
    section,
    entityId,
    entity,
    summary,
    previewSize,
    direction: 'incoming',
  });
  const outgoing = useRelationshipSection({
    section,
    entityId,
    entity,
    summary,
    previewSize,
    direction: 'outgoing',
  });

  if (incoming.profile === null) return <RelationshipUnbound sectionId={section.id} />;
  if (incoming.isPending && outgoing.isPending) return <RelationshipPending section={section} />;
  if (incoming.isError || outgoing.isError) {
    return (
      <SectionErrorState
        onRetry={() => {
          incoming.refetch();
          outgoing.refetch();
        }}
      />
    );
  }
  if (incoming.isEmpty && outgoing.isEmpty) {
    return (
      <RelationshipEmpty
        sectionId={section.id}
        label={relationshipSectionHeading(section, t, t('VIEW_RENDERER.UNTITLED_SECTION'))}
        // Proposals are the pipeline's; a reader dismisses them, never links one.
        canLink={false}
      />
    );
  }

  const rows = dedupeProposals([...outgoing.rows, ...incoming.rows]);
  const expanded = incoming.expanded && outgoing.expanded;
  return (
    <div className="space-y-2">
      <ul
        className="divide-y divide-[var(--surface-border)]"
        data-testid={`story-proposals-${section.id}`}
      >
        {rows.map((row) => (
          <ProposalRow key={row.relationshipId} row={row} entityId={entityId} />
        ))}
      </ul>
      <RelationshipFooter
        sectionId={section.id}
        footer={{
          show: incoming.footer.show || outgoing.footer.show,
          shown: rows.length,
          total: incoming.total + outgoing.total,
        }}
        expanded={expanded}
        onExpand={() => {
          incoming.expand();
          outgoing.expand();
        }}
      />
    </div>
  );
}
