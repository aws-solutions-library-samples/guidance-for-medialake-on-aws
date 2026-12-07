/**
 * QueueMembersDialog — who takes work from a queue.
 *
 * People and teams from the review directory; a team's members belong through the
 * team (their `custom:teams` claim). The set is replaced in one version-guarded write,
 * and the server checks every id against the directory. Changing members changes no
 * review: work already claimed stays with its holder.
 */

import { useEffect, useMemo, useState } from 'react';
import { useI18n } from '@/i18n';
import {
  Button,
  Checkbox,
  CheckboxGroup,
  Dialog,
  Spinner,
  toast,
} from '@/shared/components/ui/primitives';
import { logger } from '@/utils/logger';
import { useReplaceQueueMembers, useReviewDirectory } from '../../api';
import type { QueueMember, ReviewQueue } from '../../types/review';

export interface QueueMembersDialogProps {
  queue: ReviewQueue | null;
  onClose: () => void;
}

export function QueueMembersDialog({ queue, onClose }: QueueMembersDialogProps) {
  const { t } = useI18n(['review', 'common']);
  const isOpen = queue !== null;
  const { data: directory, isLoading, isError } = useReviewDirectory({ enabled: isOpen });
  const replace = useReplaceQueueMembers();

  const [users, setUsers] = useState<string[]>([]);
  const [teams, setTeams] = useState<string[]>([]);

  /* eslint-disable react-hooks/set-state-in-effect -- Intentional: re-seed from the queue when the dialog opens */
  useEffect(() => {
    if (!queue) return;
    const members = queue.members ?? [];
    setUsers(members.filter((m) => m.kind === 'user').map((m) => m.id));
    setTeams(members.filter((m) => m.kind === 'team').map((m) => m.id));
  }, [queue]);
  /* eslint-enable react-hooks/set-state-in-effect */

  const people = useMemo(
    () =>
      [...(directory?.users ?? [])].sort((a, b) =>
        (a.displayName || a.email).localeCompare(b.displayName || b.email)
      ),
    [directory]
  );
  const teamList = useMemo(
    () => [...(directory?.teams ?? [])].sort((a, b) => a.name.localeCompare(b.name)),
    [directory]
  );

  const save = () => {
    if (!queue) return;
    const members: QueueMember[] = [
      ...users.map((id) => ({ kind: 'user' as const, id })),
      ...teams.map((id) => ({ kind: 'team' as const, id })),
    ];
    replace.mutate(
      { queueId: queue.queueId, members, expectedVersion: queue.version },
      {
        onSuccess: () => {
          toast.success(t('ADMIN.QUEUES.TOAST.MEMBERS_SAVED'));
          onClose();
        },
        onError: (error) => {
          logger.error('[QueueMembersDialog] Save failed', { error });
          const status = (error as { status?: number }).status;
          toast.error(
            t(status === 409 ? 'ADMIN.QUEUES.TOAST.STALE' : 'ADMIN.QUEUES.TOAST.MEMBERS_FAILED')
          );
        },
      }
    );
  };

  return (
    <Dialog
      isOpen={isOpen}
      onClose={onClose}
      size="md"
      aria-label={t('ADMIN.QUEUES.MEMBERS.TITLE', { name: queue?.name ?? '' })}
    >
      <h2 className="mb-1 text-lg font-semibold text-[var(--color-text)]">
        {t('ADMIN.QUEUES.MEMBERS.TITLE', { name: queue?.name ?? '' })}
      </h2>
      <p className="mb-4 text-sm text-[var(--color-text-secondary)]">
        {t('ADMIN.QUEUES.MEMBERS.HINT')}
      </p>
      {isLoading ? (
        <Spinner size="sm" label={t('common:ACCESSIBILITY.LOADING')} />
      ) : isError ? (
        <p className="text-sm text-danger" role="alert">
          {t('ADMIN.QUEUES.MEMBERS.DIRECTORY_FAILED')}
        </p>
      ) : (
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <div className="max-h-72 overflow-y-auto rounded-lg border border-border p-2">
            <CheckboxGroup
              label={t('ADMIN.QUEUES.MEMBERS.PEOPLE')}
              value={users}
              onChange={setUsers}
            >
              {people.map((user) => (
                <Checkbox key={user.id} value={user.id}>
                  {user.displayName || user.email}
                </Checkbox>
              ))}
            </CheckboxGroup>
          </div>
          <div className="max-h-72 overflow-y-auto rounded-lg border border-border p-2">
            <CheckboxGroup
              label={t('ADMIN.QUEUES.MEMBERS.TEAMS')}
              value={teams}
              onChange={setTeams}
            >
              {teamList.map((team) => (
                <Checkbox key={team.id} value={team.id}>
                  {team.name}
                </Checkbox>
              ))}
            </CheckboxGroup>
          </div>
        </div>
      )}
      <div className="mt-6 flex justify-end gap-2">
        <Button variant="ghost" onPress={onClose}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button
          variant="primary"
          onPress={save}
          isDisabled={replace.isPending || isLoading || isError}
        >
          {t('common:ACTIONS.SAVE')}
        </Button>
      </div>
    </Dialog>
  );
}
