/**
 * TeamAssignmentPanel
 *
 * Surface card showing teams assigned to a permission set,
 * with assign input and unassign buttons.
 */

import { useEffect, useState } from 'react';
import { Button, Surface, Select, SelectItem, Spinner } from '@/shared/components/ui/primitives';
import { Plus, X } from 'lucide-react';
import { useI18n } from '@/i18n';
import { formatDate } from '@/features/asset-detail/utils/metadata-formatters';
import { useTeams } from '@/features/settings/teams/api';
import { usePermissionSetTeams, useAssignTeam, useUnassignTeam } from '../hooks/useTeamHooks';
import { toast } from '@/shared/components/ui/primitives';

interface TeamAssignmentPanelProps {
  permissionSetId: string;
  readOnly?: boolean;
  /** Called with the team chosen in the picker (or ''), before it is assigned. */
  onCandidateChange?: (teamId: string) => void;
  /** Resolves the set to assign to, just before the assignment (see `UserAssignmentPanel`). */
  beforeAssign?: () => Promise<string>;
  /** Shown in place of the picker when the team list could not be read. */
  pickerError?: string;
}

export function TeamAssignmentPanel({
  permissionSetId,
  readOnly,
  onCandidateChange,
  beforeAssign,
  pickerError,
}: TeamAssignmentPanelProps) {
  const { t } = useI18n(['permissions', 'common']);
  const [selectedTeamId, setSelectedTeamId] = useState('');
  const [unassigningTeam, setUnassigningTeam] = useState<string | null>(null);
  useEffect(() => onCandidateChange?.(selectedTeamId), [onCandidateChange, selectedTeamId]);
  const { data: teams, isLoading } = usePermissionSetTeams(permissionSetId);
  const { data: allTeams, isError: teamsFailed } = useTeams();
  const [preparing, setPreparing] = useState(false);
  const assignTeam = useAssignTeam();
  const unassignTeam = useUnassignTeam();

  // Resolve a team id (== Cognito group name, the stored `teamName`) to its
  // friendly name for the assigned-list rows + the picker.
  const nameFor = (teamId: string): string =>
    allTeams?.find((tm) => tm.teamId === teamId)?.name ?? teamId;

  // Offer only teams NOT already assigned, by friendly name.
  const assignedIds = new Set((teams ?? []).map((tm) => tm.teamName));
  const assignableTeams = (allTeams ?? []).filter((tm) => !assignedIds.has(tm.teamId));

  const assignTo = (setId: string, teamName: string) => {
    assignTeam.mutate(
      { permissionSetId: setId, teamName },
      {
        onSuccess: () => {
          setSelectedTeamId('');
          toast.success(t('TEAMS.ASSIGN_SUCCESS'));
        },
        onError: () => toast.error(t('TEAMS.ASSIGN_ERROR')),
      }
    );
  };

  const handleAssign = () => {
    const teamName = selectedTeamId.trim();
    if (!teamName) return;
    if (!beforeAssign) return assignTo(permissionSetId, teamName);
    setPreparing(true);
    beforeAssign()
      .then((setId) => assignTo(setId, teamName))
      .catch(() => undefined)
      .finally(() => setPreparing(false));
  };

  const handleUnassign = (teamName: string) => {
    setUnassigningTeam(teamName);
    unassignTeam.mutate(
      { permissionSetId, teamName },
      {
        onSuccess: () => {
          setUnassigningTeam(null);
          toast.success(t('TEAMS.UNASSIGN_SUCCESS'));
        },
        onError: () => {
          setUnassigningTeam(null);
          toast.error(t('TEAMS.UNASSIGN_ERROR'));
        },
      }
    );
  };

  return (
    <Surface variant="card" className="p-4">
      <h3 className="text-sm font-medium text-[var(--color-text)] mb-3">{t('TEAMS.TITLE')}</h3>

      {!readOnly && teamsFailed && pickerError && (
        <p role="alert" className="text-sm text-danger mb-3">
          {pickerError}
        </p>
      )}

      {!readOnly && (
        <div className="flex items-end gap-2 mb-3">
          <div className="flex-1">
            <Select
              aria-label={t('TEAMS.INPUT_PLACEHOLDER')}
              items={assignableTeams}
              selectedKey={selectedTeamId || null}
              onSelectionChange={(key) => setSelectedTeamId(String(key))}
              placeholder={t('TEAMS.INPUT_PLACEHOLDER')}
            >
              {(tm) => <SelectItem id={tm.teamId}>{tm.name}</SelectItem>}
            </Select>
          </div>
          <Button
            variant="ghost"
            size="sm"
            onPress={handleAssign}
            isDisabled={!selectedTeamId.trim()}
            isPending={assignTeam.isPending || preparing}
          >
            <Plus className="w-4 h-4" />
          </Button>
        </div>
      )}

      {isLoading ? (
        <div className="flex justify-center py-4">
          <Spinner size="sm" />
        </div>
      ) : !teams || teams.length === 0 ? (
        <p className="text-xs text-[var(--color-text-secondary)] py-2">{t('TEAMS.NO_TEAMS')}</p>
      ) : (
        <ul className="space-y-2">
          {teams.map((team) => (
            <li
              key={team.teamName}
              className="flex items-center justify-between py-1.5 px-2 rounded-md hover:bg-[var(--surface-bg-hover)] transition-colors"
            >
              <div>
                <span className="text-sm text-[var(--color-text)]">{nameFor(team.teamName)}</span>
                {team.assignedAt && (
                  <p className="text-xs text-[var(--color-text-secondary)]">
                    {formatDate(team.assignedAt)}
                  </p>
                )}
              </div>
              {!readOnly && (
                <Button
                  variant="ghost"
                  size="sm"
                  onPress={() => handleUnassign(team.teamName)}
                  isPending={unassignTeam.isPending && unassigningTeam === team.teamName}
                  aria-label={t('TEAMS.UNASSIGN', { team: nameFor(team.teamName) })}
                >
                  <X className="w-3.5 h-3.5 text-danger" />
                </Button>
              )}
            </li>
          ))}
        </ul>
      )}
    </Surface>
  );
}
