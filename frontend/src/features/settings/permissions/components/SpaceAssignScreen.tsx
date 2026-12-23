/**
 * Console's Assign screen: give a Space to Teams and users, and take it away again.
 *
 * Every Space in the registry gets one permission set that grants only `spaces.<id>:open`.
 * The first time a Team or user is added to a Space, the set is created (and a race with
 * another administrator is settled); looking at the screen writes nothing. Teams and users are
 * assigned through the same panels the permission editor uses. Nothing here is a new route; the
 * server's own checks (`permissions:create`, `permissions.assignments:add/remove`) are the gate.
 * A read that fails is said so where its result would have been, never left silent.
 */
import { useCallback, useMemo, useState } from 'react';
import { useQueries, useQueryClient } from '@tanstack/react-query';
import { Info, TriangleAlert } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Spinner, toast } from '@/shared/components/ui/primitives';
import { spaceRegistry } from '@/features/spaces/registry';
import { useAllTenantUsers } from '@/features/users/api/usersHooks';
import { usePermissionSetTeams } from '../hooks/useTeamHooks';
import { usePermissionSetUsers } from '../hooks/useUserHooks';
import { SpaceSetArchivedError, prepareAssign } from '../spaces/api';
import { useCanAssignSpaces, useMemberSizes, useSpaceSet, useTeamMemberIds } from '../spaces/hooks';
import { CLAIM_LIMIT_BYTES } from '../spaces/tokenSize';
import { TeamAssignmentPanel } from './TeamAssignmentPanel';
import { UserAssignmentPanel } from './UserAssignmentPanel';

/** shortcut: the warning measures at most this many members at once. Raise it with a batch route. */
const MAX_MEMBERS_MEASURED = 50;
const NAMED_IN_WARNING = 5;

function SizeWarning({
  spaceId,
  userIds,
  unreadTeams,
}: {
  spaceId: string;
  userIds: readonly string[];
  unreadTeams: readonly string[];
}) {
  const { t } = useI18n('common');
  const { data: allUsers } = useAllTenantUsers();
  const measured = useMemo(() => userIds.slice(0, MAX_MEMBERS_MEASURED), [userIds]);
  const { sizes, failed, rolesAssumed, isLoading } = useMemberSizes(spaceId, measured);
  const label = useMemo(() => {
    const map = new Map<string, string>();
    for (const u of allUsers?.data.items ?? []) map.set(u.userId, u.email || u.userId);
    return (id: string) => map.get(id) ?? id;
  }, [allUsers]);

  const flagged = sizes.filter((s) => s.state !== 'ok');
  const over = flagged.some((s) => s.state === 'over');
  const names = flagged.slice(0, NAMED_IN_WARNING).map((s) => `${label(s.userId)} (${s.bytes})`);
  const notices = [
    unreadTeams.length > 0 && (
      <p key="teams" data-testid="space-size-teams-unread">
        {t('SPACES.ASSIGN_SIZE_TEAMS_UNREAD', { names: unreadTeams.join(', ') })}
      </p>
    ),
    failed.length > 0 && (
      <p key="failed" data-testid="space-size-unmeasured">
        {t('SPACES.ASSIGN_SIZE_UNMEASURED', {
          count: failed.length,
          names: failed.slice(0, NAMED_IN_WARNING).map(label).join(', '),
        })}
      </p>
    ),
    userIds.length > MAX_MEMBERS_MEASURED && (
      <p key="cut" data-testid="space-size-truncated">
        {t('SPACES.ASSIGN_SIZE_TRUNCATED', {
          measured: MAX_MEMBERS_MEASURED,
          total: userIds.length,
        })}
      </p>
    ),
    rolesAssumed && !isLoading && (
      <p key="roles" data-testid="space-size-roles-assumed">
        {t('SPACES.ASSIGN_SIZE_ROLES_ASSUMED')}
      </p>
    ),
  ].filter(Boolean);

  return (
    <>
      {flagged.length > 0 && (
        <div
          role="alert"
          data-testid="space-size-warning"
          className="flex items-start gap-2 text-sm text-[var(--color-text)]"
        >
          <TriangleAlert className="w-4 h-4 shrink-0 mt-0.5 text-warning" />
          <div>
            <p>
              {t(over ? 'SPACES.ASSIGN_SIZE_OVER' : 'SPACES.ASSIGN_SIZE_NEAR', {
                count: flagged.length,
                limit: CLAIM_LIMIT_BYTES,
                names: names.join(', '),
              })}
            </p>
            <p className="text-xs text-[var(--color-text-secondary)]">
              {t('SPACES.ASSIGN_SIZE_UNIT')}
            </p>
          </div>
        </div>
      )}
      {notices.length > 0 && (
        <div
          role="status"
          data-testid="space-size-notices"
          className="space-y-1 text-sm text-[var(--color-text-secondary)]"
        >
          {notices}
        </div>
      )}
    </>
  );
}

function SpaceAssignPanel({ spaceId, spaceName }: { spaceId: string; spaceName: string }) {
  const { t } = useI18n('common');
  const queryClient = useQueryClient();
  const { set, isLoading, isError } = useSpaceSet(spaceId);
  const setId = set?.permissionSetId ?? '';
  const { data: assignedUsers } = usePermissionSetUsers(setId || undefined);
  const { data: assignedTeams } = usePermissionSetTeams(setId || undefined);
  const [candidateUser, setCandidateUser] = useState<string | null>(null);
  const [candidateTeam, setCandidateTeam] = useState('');
  const onCandidateUser = useCallback((id: string | null) => setCandidateUser(id), []);
  const onCandidateTeam = useCallback((id: string) => setCandidateTeam(id), []);

  // The Space's set is made by its first assignment, never by looking at the screen. A second
  // set that could not be archived is named; an archived set with no live one stops the add.
  const prepare = useCallback(async () => {
    try {
      const { set: target, spare } = await prepareAssign(spaceId);
      if (spare) {
        toast.warning(
          t('SPACES.ASSIGN_SECOND_SET', { name: spare.name, id: spare.permissionSetId })
        );
      }
      await queryClient.invalidateQueries({ queryKey: ['spaceAssign', 'sets'] });
      return target.permissionSetId;
    } catch (error) {
      toast.error(
        error instanceof SpaceSetArchivedError
          ? t('SPACES.ASSIGN_SET_ARCHIVED', { space: spaceName })
          : t('SPACES.ASSIGN_SET_FAILED', { space: spaceName })
      );
      throw error;
    }
  }, [spaceId, spaceName, queryClient, t]);

  const teamIds = useMemo(
    () => [
      ...(assignedTeams ?? []).map((tm) => tm.teamName),
      ...(candidateTeam ? [candidateTeam] : []),
    ],
    [assignedTeams, candidateTeam]
  );
  const teamMembers = useTeamMemberIds(teamIds);
  const userIds = useMemo(
    () => [
      ...new Set([
        ...(candidateUser ? [candidateUser] : []),
        ...(assignedUsers ?? []),
        ...teamMembers.ids,
      ]),
    ],
    [assignedUsers, candidateUser, teamMembers.ids]
  );

  if (isLoading) return <Spinner size="sm" />;
  if (isError) {
    return (
      <p role="alert" data-testid="space-load-error" className="text-sm text-danger">
        {t('SPACES.ASSIGN_LOAD_ERROR')}
      </p>
    );
  }

  return (
    <div className="space-y-4">
      {!set && (
        <p className="text-sm text-[var(--color-text-secondary)]">
          {t('SPACES.ASSIGN_NO_SET_YET', { space: spaceName })}
        </p>
      )}
      <SizeWarning spaceId={spaceId} userIds={userIds} unreadTeams={teamMembers.failed} />
      <TeamAssignmentPanel
        permissionSetId={setId}
        onCandidateChange={onCandidateTeam}
        beforeAssign={prepare}
        pickerError={t('SPACES.ASSIGN_PICKER_ERROR')}
      />
      <UserAssignmentPanel
        permissionSetId={setId}
        onCandidateChange={onCandidateUser}
        beforeAssign={prepare}
        pickerError={t('SPACES.ASSIGN_PICKER_ERROR')}
      />
    </div>
  );
}

export function SpaceAssignScreen() {
  const { t } = useI18n('common');
  const canAssign = useCanAssignSpaces();
  const ids = spaceRegistry.ids();
  const manifests = useQueries({
    queries: ids.map((id) => ({
      queryKey: ['spaceAssign', 'manifest', id],
      queryFn: () => spaceRegistry.manifest(id),
      staleTime: Infinity,
    })),
  });
  const [picked, setPicked] = useState<string | null>(null);
  const selected = picked && ids.includes(picked) ? picked : (ids[0] ?? null);
  const nameOf = (id: string) => manifests[ids.indexOf(id)]?.data?.name ?? id;

  if (!canAssign) {
    return (
      <div className="mx-auto max-w-screen-xl px-6 py-6" data-testid="space-assign-denied">
        <p className="text-sm text-[var(--color-text-secondary)]">{t('SPACES.ASSIGN_DENIED')}</p>
      </div>
    );
  }

  return (
    <div className="mx-auto max-w-screen-xl px-6 py-6 space-y-6">
      <div>
        <h1 className="text-2xl font-semibold text-[var(--color-text)]">
          {t('SPACES.ASSIGN_TITLE')}
        </h1>
        <p className="text-sm text-[var(--color-text-secondary)] mt-1">
          {t('SPACES.ASSIGN_SUBTITLE')}
        </p>
      </div>

      <div
        role="note"
        data-testid="space-assign-delay-notice"
        className="flex items-start gap-2 text-sm text-[var(--color-text-secondary)]"
      >
        <Info className="w-4 h-4 shrink-0 mt-0.5" />
        <span>{t('SPACES.ASSIGN_DELAY_NOTICE')}</span>
      </div>

      {ids.length === 0 ? (
        <p className="text-sm text-[var(--color-text-secondary)]">{t('SPACES.ASSIGN_NO_SPACES')}</p>
      ) : (
        <div className="flex flex-col md:flex-row gap-6">
          <ul className="md:w-56 space-y-1" aria-label={t('SPACES.ASSIGN_SPACE_LIST')}>
            {ids.map((id) => (
              <li key={id}>
                <Button
                  variant={id === selected ? 'primary' : 'ghost'}
                  className="w-full justify-start"
                  aria-pressed={id === selected}
                  onPress={() => setPicked(id)}
                >
                  {nameOf(id)}
                </Button>
              </li>
            ))}
          </ul>
          <div className="flex-1 min-w-0">
            {selected && (
              <SpaceAssignPanel key={selected} spaceId={selected} spaceName={nameOf(selected)} />
            )}
          </div>
        </div>
      )}
    </div>
  );
}
