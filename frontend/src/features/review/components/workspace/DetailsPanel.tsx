/**
 * DetailsPanel — review metadata.
 *
 * Type, requester, due date, instructions, and — when the review was created by
 * a workflow or agent — the agent/pipeline context. Read-only projection of the
 * review aggregate (server state owned by TanStack Query).
 */

import { Bot, Workflow } from 'lucide-react';
import { Badge, Tooltip } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import type { Review, ReviewType } from '../../types/review';
import { useReviewQueues } from '../../api';
import { useUserLabels } from '@/shared/hooks/useUserLabels';
import {
  formatDateTime,
  formatRelativeTime,
  priorityBadgeVariant,
  priorityKey,
  statusBadgeVariant,
  statusKey,
} from '../../utils/review-formatters';

interface DetailsPanelProps {
  review: Review;
  reviewType: ReviewType | null;
}

export function DetailsPanel({ review, reviewType }: DetailsPanelProps) {
  const { t, i18n } = useI18n('review');
  const locale = i18n.language;
  const { resolveUser } = useUserLabels();
  const { data: queues } = useReviewQueues();
  const queueLabel = queues?.find((q) => q.queueId === review.queueId)?.name ?? review.queueId;
  const hasAgentContext = review.createdByType === 'agent' || review.createdByType === 'workflow';

  const assigneeLabel =
    review.assignees.length === 0
      ? t('TABLE.WAITING_IN_QUEUE')
      : review.assignees.map((id) => resolveUser(id)).join(', ');

  return (
    <div className="space-y-4 p-3 text-sm">
      {/* Status first: once decided, the decision controls are gone and this badge is the
          only place the outcome shows. */}
      <div className="flex flex-wrap items-center gap-2">
        <Badge variant={statusBadgeVariant(review.status)} data-testid="review-status">
          {t(statusKey(review.status))}
        </Badge>
        <Badge variant={priorityBadgeVariant(review.priority)}>
          {t(priorityKey(review.priority))}
        </Badge>
        {reviewType && <Badge variant="default">{reviewType.name}</Badge>}
      </div>

      <dl className="space-y-3">
        <div>
          <dt className="text-xs font-semibold uppercase tracking-wide text-text-secondary">
            {t('WORKSPACE.DETAILS.REQUESTER')}
          </dt>
          <dd className="text-text">
            <Tooltip content={review.createdBy}>
              <span>{resolveUser(review.createdBy)}</span>
            </Tooltip>
          </dd>
        </div>
        <div>
          <dt className="text-xs font-semibold uppercase tracking-wide text-text-secondary">
            {t('WORKSPACE.DETAILS.DUE_DATE')}
          </dt>
          <dd className="text-text">
            {review.dueAt ? (
              <>
                {formatDateTime(review.dueAt, locale)}
                <span className="ml-1 text-xs text-text-secondary">
                  ({formatRelativeTime(review.dueAt, locale)})
                </span>
              </>
            ) : (
              '—'
            )}
          </dd>
        </div>
        <div>
          <dt className="text-xs font-semibold uppercase tracking-wide text-text-secondary">
            {t('WORKSPACE.DETAILS.ASSIGNEES')}
          </dt>
          <dd className="text-text">{assigneeLabel || '—'}</dd>
        </div>
        <div>
          <dt className="text-xs font-semibold uppercase tracking-wide text-text-secondary">
            {t('WORKSPACE.DETAILS.QUEUE')}
          </dt>
          <dd className="text-text">{queueLabel}</dd>
        </div>
        {review.instructions && (
          <div>
            <dt className="text-xs font-semibold uppercase tracking-wide text-text-secondary">
              {t('WORKSPACE.DETAILS.INSTRUCTIONS')}
            </dt>
            <dd className="whitespace-pre-line text-text">{review.instructions}</dd>
          </div>
        )}
      </dl>

      {(review.changeRequests?.length ?? 0) > 0 && (
        <div className="rounded-md border border-border bg-[var(--surface-bg)] p-3">
          <p className="mb-2 text-xs font-semibold uppercase tracking-wide text-text-secondary">
            {t('WORKSPACE.DETAILS.CHANGE_REQUESTS')}
          </p>
          <ul className="space-y-2">
            {review.changeRequests?.map((cr) => {
              const isOpen = (cr.status ?? '').toLowerCase() === 'open';
              return (
                <li key={cr.changeRequestId} className="space-y-0.5 text-xs">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-medium text-text">{resolveUser(cr.createdBy)}</span>
                    <Badge variant={isOpen ? 'warning' : 'success'}>
                      {isOpen ? t('WORKSPACE.DETAILS.CR_OPEN') : t('WORKSPACE.DETAILS.CR_RESOLVED')}
                    </Badge>
                  </div>
                  <p className="whitespace-pre-line text-text">{cr.instructions}</p>
                  {cr.createdAt && (
                    <p className="text-text-secondary">{formatDateTime(cr.createdAt, locale)}</p>
                  )}
                </li>
              );
            })}
          </ul>
        </div>
      )}

      {hasAgentContext && (
        <div className="rounded-md border border-border bg-[var(--surface-bg)] p-3">
          <p className="mb-1 flex items-center gap-2 text-xs font-semibold uppercase tracking-wide text-text-secondary">
            {review.createdByType === 'agent' ? <Bot size={14} /> : <Workflow size={14} />}
            {t('WORKSPACE.DETAILS.AGENT_CONTEXT')}
          </p>
          <dl className="space-y-1 text-xs">
            {review.agentId && (
              <div className="flex justify-between gap-2">
                <dt className="text-text-secondary">{t('WORKSPACE.DETAILS.AGENT_ID')}</dt>
                <dd className="truncate text-text">{review.agentId}</dd>
              </div>
            )}
            {review.pipelineId && (
              <div className="flex justify-between gap-2">
                <dt className="text-text-secondary">{t('WORKSPACE.DETAILS.PIPELINE_ID')}</dt>
                <dd className="truncate text-text">{review.pipelineId}</dd>
              </div>
            )}
            {review.agentExecutionId && (
              <div className="flex justify-between gap-2">
                <dt className="text-text-secondary">{t('WORKSPACE.DETAILS.EXECUTION_ID')}</dt>
                <dd className="truncate text-text">{review.agentExecutionId}</dd>
              </div>
            )}
          </dl>
        </div>
      )}
    </div>
  );
}
