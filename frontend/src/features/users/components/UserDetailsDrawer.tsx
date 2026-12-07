/**
 * UserDetailsDrawer — one tenant user: identity, name edit, team membership.
 *
 * The API (`GET/PATCH /users/{id}`, `GET/POST/DELETE /users/{id}/teams`)
 * existed with no UI, so an admin could not correct a name or see or change a
 * user's teams after creation. Teams shown here are the caller tenant's teams
 * only; the API filters out other tenants' groups.
 */

import { useMemo, useState } from 'react';
import { X } from 'lucide-react';
import { useI18n } from '@/i18n';
import { usePermission } from '@/authorization';
import {
  Button,
  Chip,
  Dialog,
  Input,
  Select,
  SelectItem,
  Skeleton,
  toast,
} from '@/shared/components/ui/primitives';
import {
  useAddUserToTeams,
  useAvailableTeams,
  useRemoveUserFromTeam,
  useUpdateUser,
  useUserTeams,
} from '../api';
import type { UserSummary } from '../types/users.types';
import { actionErrorKey } from '../utils/actionErrorKey';
import { userDisplayName } from './users-columns';

interface UserDetailsDrawerProps {
  user: UserSummary | null;
  onClose: () => void;
}

export function UserDetailsDrawer({ user, onClose }: UserDetailsDrawerProps) {
  const { t } = useI18n('settings');
  return (
    <Dialog
      isOpen={!!user}
      onClose={onClose}
      placement="right"
      size="md"
      aria-label={t('USERS.DETAILS.TITLE')}
    >
      {user && <UserDetails key={user.userId} user={user} onClose={onClose} />}
    </Dialog>
  );
}

function UserDetails({ user, onClose }: { user: UserSummary; onClose: () => void }) {
  const { t } = useI18n(['settings', 'common']);
  const { can } = usePermission();
  const canUpdate = can('update', 'User');

  // Fresh state per user: the parent keys this component by userId.
  const [givenName, setGivenName] = useState(user.givenName ?? '');
  const [familyName, setFamilyName] = useState(user.familyName ?? '');

  const updateUser = useUpdateUser(user.userId);
  const nameChanged =
    givenName.trim() !== (user.givenName ?? '') || familyName.trim() !== (user.familyName ?? '');

  const saveName = () => {
    updateUser.mutate(
      { givenName: givenName.trim(), familyName: familyName.trim() },
      {
        onSuccess: () => toast.success(t('USERS.DETAILS.NAME_SAVED')),
        onError: (error) => toast.error(t(actionErrorKey(error))),
      }
    );
  };

  const teamsQuery = useUserTeams(user.userId);
  const { data: tenantTeams } = useAvailableTeams();
  const addTeams = useAddUserToTeams(user.userId);
  const removeTeam = useRemoveUserFromTeam(user.userId);
  const [teamToAdd, setTeamToAdd] = useState('');

  const memberTeamIds = useMemo(
    () => new Set((teamsQuery.data ?? []).map((team) => team.teamId)),
    [teamsQuery.data]
  );
  const addableTeams = useMemo(
    () => (tenantTeams ?? []).filter((team) => !memberTeamIds.has(team.teamId)),
    [tenantTeams, memberTeamIds]
  );

  const addTeam = () => {
    if (!teamToAdd) return;
    addTeams.mutate([teamToAdd], {
      onSuccess: (result) => {
        if (result?.failed?.length) {
          toast.warning(t('USERS.DETAILS.TEAM_ADD_FAILED', { teams: result.failed.join(', ') }));
        } else {
          toast.success(t('USERS.DETAILS.TEAM_ADDED'));
        }
        setTeamToAdd('');
      },
      onError: (error) => toast.error(t(actionErrorKey(error))),
    });
  };

  const dropTeam = (teamId: string) => {
    removeTeam.mutate(teamId, {
      onSuccess: () => toast.success(t('USERS.DETAILS.TEAM_REMOVED')),
      onError: (error) => toast.error(t(actionErrorKey(error))),
    });
  };

  return (
    // The Dialog primitive owns the padding box; this only stacks the sections.
    <div className="flex h-full flex-col gap-6">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 className="truncate text-lg font-semibold text-text">{userDisplayName(user)}</h2>
          <p className="truncate text-sm text-text-secondary">{user.email}</p>
        </div>
        <Button
          isIconOnly
          size="sm"
          variant="ghost"
          onPress={onClose}
          aria-label={t('common:ACTIONS.CLOSE')}
        >
          <X className="h-4 w-4" />
        </Button>
      </div>

      <section className="space-y-3" aria-labelledby="user-details-name">
        <h3 id="user-details-name" className="text-sm font-semibold text-text">
          {t('USERS.DETAILS.NAME_SECTION')}
        </h3>
        <div className="grid grid-cols-2 gap-3">
          <Input
            aria-label={t('USERS.FIRST_NAME')}
            placeholder={t('USERS.FIRST_NAME')}
            value={givenName}
            onChange={setGivenName}
            isDisabled={!canUpdate}
            maxLength={100}
          />
          <Input
            aria-label={t('USERS.LAST_NAME')}
            placeholder={t('USERS.LAST_NAME')}
            value={familyName}
            onChange={setFamilyName}
            isDisabled={!canUpdate}
            maxLength={100}
          />
        </div>
        {canUpdate && (
          <Button
            size="sm"
            variant="primary"
            onPress={saveName}
            isDisabled={!nameChanged || updateUser.isPending}
          >
            {updateUser.isPending ? t('common:LOADING.ACTION') : t('common:ACTIONS.SAVE')}
          </Button>
        )}
      </section>

      <section className="space-y-3" aria-labelledby="user-details-teams">
        <h3 id="user-details-teams" className="text-sm font-semibold text-text">
          {t('USERS.DETAILS.TEAMS_SECTION')}
        </h3>
        {teamsQuery.isLoading ? (
          <Skeleton className="h-8 w-full rounded-lg" />
        ) : teamsQuery.isError ? (
          <p className="text-sm text-danger">{t('USERS.DETAILS.TEAMS_ERROR')}</p>
        ) : (teamsQuery.data ?? []).length === 0 ? (
          <p className="text-sm text-text-secondary">{t('USERS.DETAILS.NO_TEAMS')}</p>
        ) : (
          <ul className="flex flex-wrap gap-2">
            {(teamsQuery.data ?? []).map((team) => (
              <li key={team.teamId}>
                <Chip size="sm">
                  {team.teamName}
                  {canUpdate && (
                    <button
                      type="button"
                      className="ml-1 text-text-secondary hover:text-text"
                      onClick={() => dropTeam(team.teamId)}
                      disabled={removeTeam.isPending}
                      aria-label={t('USERS.DETAILS.REMOVE_TEAM', { team: team.teamName })}
                    >
                      <X className="h-3 w-3" />
                    </button>
                  )}
                </Chip>
              </li>
            ))}
          </ul>
        )}
        {canUpdate && addableTeams.length > 0 && (
          <div className="flex items-end gap-2">
            <div className="flex-1">
              <Select
                aria-label={t('USERS.DETAILS.ADD_TEAM')}
                placeholder={t('USERS.DETAILS.ADD_TEAM')}
                items={addableTeams.map((team) => ({ id: team.teamId, label: team.name }))}
                selectedKey={teamToAdd || null}
                onSelectionChange={(key) => setTeamToAdd(key ? String(key) : '')}
              >
                {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
              </Select>
            </div>
            <Button
              size="sm"
              variant="secondary"
              onPress={addTeam}
              isDisabled={!teamToAdd || addTeams.isPending}
            >
              {t('USERS.DETAILS.ADD')}
            </Button>
          </div>
        )}
      </section>
    </div>
  );
}
