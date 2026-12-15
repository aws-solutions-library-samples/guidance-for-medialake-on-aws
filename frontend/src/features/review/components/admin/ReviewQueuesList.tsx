/**
 * ReviewQueuesList — the queue admin list.
 *
 * Each queue shows its members, claim lease and overdue grace. A queue with no members
 * is flagged: only admins see its reviews and nobody is told when one arrives. System
 * queues (General, Identity) can be edited and staffed but never deleted.
 */

import { useMemo } from 'react';
import { Pencil, Trash2, Users } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Badge, Button, Spinner, Surface } from '@/shared/components/ui/primitives';
import { useReviewQueues } from '../../api';
import { useUserLabels } from '@/shared/hooks/useUserLabels';
import type { ReviewQueue } from '../../types/review';

export interface ReviewQueuesListProps {
  onEdit: (queue: ReviewQueue) => void;
  onMembers: (queue: ReviewQueue) => void;
  onDelete: (queue: ReviewQueue) => void;
}

export function ReviewQueuesList({ onEdit, onMembers, onDelete }: ReviewQueuesListProps) {
  const { t } = useI18n(['review', 'common']);
  const { data, isLoading, error } = useReviewQueues();
  const { resolveUser, resolveTeam } = useUserLabels();

  const queues = useMemo(() => data ?? [], [data]);

  if (isLoading) {
    return (
      <div className="flex items-center justify-center py-24">
        <Spinner size="lg" label={t('common:ACCESSIBILITY.LOADING')} />
      </div>
    );
  }

  if (error) {
    return <div className="py-12 text-center text-danger">{t('ADMIN.QUEUES.LOAD_FAILED')}</div>;
  }

  if (queues.length === 0) {
    return (
      <div className="py-16 text-center">
        <p className="text-sm text-[var(--color-text-secondary)]">{t('ADMIN.QUEUES.EMPTY')}</p>
      </div>
    );
  }

  return (
    <div className="space-y-3" data-testid="review-queues-list">
      {queues.map((queue) => {
        const members = queue.members ?? [];
        const memberNames = members
          .map((m) => (m.kind === 'team' ? resolveTeam(m.id) : resolveUser(m.id)))
          .join(', ');
        const grace =
          queue.overdueGraceHours == null
            ? t('ADMIN.QUEUES.GRACE_FROM_TYPE')
            : t('ADMIN.QUEUES.GRACE_HOURS', { hours: queue.overdueGraceHours });
        return (
          <Surface key={queue.queueId} variant="card">
            <Surface.Body>
              <div className="flex items-center justify-between gap-4">
                <div className="min-w-0">
                  <div className="flex items-center gap-2">
                    <h3 className="truncate font-medium text-[var(--color-text)]">{queue.name}</h3>
                    {queue.isSystem && (
                      <Badge variant="primary">{t('ADMIN.QUEUES.SYSTEM_BADGE')}</Badge>
                    )}
                    {members.length === 0 && (
                      <Badge variant="warning">{t('ADMIN.QUEUES.UNSTAFFED_BADGE')}</Badge>
                    )}
                  </div>
                  {queue.description && (
                    <p className="mt-0.5 truncate text-sm text-[var(--color-text-secondary)]">
                      {queue.description}
                    </p>
                  )}
                  <p className="mt-1 text-xs text-[var(--color-text-secondary)]">
                    {t('ADMIN.QUEUES.SUMMARY', {
                      lease: queue.claimLeaseMinutes,
                      grace,
                      members: memberNames || t('ADMIN.QUEUES.NO_MEMBERS'),
                    })}
                  </p>
                </div>

                <div className="flex shrink-0 items-center gap-2">
                  <Button
                    variant="ghost"
                    size="sm"
                    aria-label={t('ADMIN.QUEUES.MEMBERS.ACTION')}
                    onPress={() => onMembers(queue)}
                  >
                    <Users className="h-4 w-4" aria-hidden="true" />
                  </Button>
                  <Button
                    variant="ghost"
                    size="sm"
                    aria-label={t('common:ACTIONS.EDIT')}
                    onPress={() => onEdit(queue)}
                  >
                    <Pencil className="h-4 w-4" aria-hidden="true" />
                  </Button>
                  {!queue.isSystem && (
                    <Button
                      variant="ghost"
                      size="sm"
                      aria-label={t('common:ACTIONS.DELETE')}
                      onPress={() => onDelete(queue)}
                    >
                      <Trash2 className="h-4 w-4 text-danger" aria-hidden="true" />
                    </Button>
                  )}
                </div>
              </div>
            </Surface.Body>
          </Surface>
        );
      })}
    </div>
  );
}
