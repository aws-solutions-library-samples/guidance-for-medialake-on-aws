/**
 * TeamPermissionSets
 *
 * Permission set assignment/unassignment UI for a team. Uses the GUARDED
 * permissions endpoints — `POST/DELETE /permissions/{psId}/teams` —
 * which enforce the platform self-escalation guard (a tenant admin cannot
 * assign a platform-scoped set to a team). Members' effective grants
 * pick up the set by the next token refresh.
 */

import { useState } from 'react';
import { useI18n } from '@/i18n';
import {
  Surface,
  Button,
  Badge,
  Chip,
  Select,
  SelectItem,
  ignoreCleared,
} from '@/shared/components/ui/primitives';
import { useTeamPermissions } from '@/authorization';
import { Shield, Plus, X } from 'lucide-react';
import { usePermissionSets } from '@/features/settings/permissions/hooks';
import {
  useTeamPermissionSets,
  useAssignTeamPermissionSet,
  useUnassignTeamPermissionSet,
} from '../api';

interface TeamPermissionSetsProps {
  teamId: string;
}

export function TeamPermissionSets({ teamId }: TeamPermissionSetsProps) {
  const { t } = useI18n(['settings', 'common']);
  const { canUpdate } = useTeamPermissions();
  const { data: allSets } = usePermissionSets();
  // Read the AUTHORITATIVE assignments (permissions-domain TEAM_PS_ASSIGNMENT
  // records), NOT the stale teams-table `assignedPermissionSets` column that the
  // guarded assignment path no longer writes.
  const { data: assignedIds } = useTeamPermissionSets(teamId);
  const assignPs = useAssignTeamPermissionSet(teamId);
  const unassignPs = useUnassignTeamPermissionSet(teamId);
  const [selectedPsId, setSelectedPsId] = useState('');

  const permissionSets = assignedIds ?? [];

  // Resolve a permission-set id to its friendly name (for chips + the picker).
  const nameFor = (psId: string): string =>
    allSets?.find((s) => s.permissionSetId === psId)?.name ?? psId;

  // Offer only sets NOT already assigned, by friendly name.
  const assignableSets = (allSets ?? []).filter((s) => !permissionSets.includes(s.permissionSetId));

  const handleAdd = () => {
    const psId = selectedPsId.trim();
    if (!psId || permissionSets.includes(psId)) return;

    assignPs.mutate(psId, { onSuccess: () => setSelectedPsId('') });
  };

  const handleRemove = (psId: string) => {
    unassignPs.mutate(psId);
  };

  return (
    <Surface variant="card">
      <Surface.Header>
        <div className="flex items-center justify-between w-full">
          <div className="flex items-center gap-2">
            <Shield className="w-4 h-4 text-[var(--color-text-secondary)]" />
            <h2 className="text-sm font-medium text-[var(--color-text)]">
              {t('TEAMS.PERMISSION_SETS_MANAGE')}
            </h2>
            <Badge variant="default">{permissionSets.length}</Badge>
          </div>
        </div>
      </Surface.Header>
      <Surface.Body>
        {permissionSets.length === 0 ? (
          <p className="text-sm text-[var(--color-text-secondary)]">
            {t('TEAMS.PERMISSION_SETS_EMPTY')}
          </p>
        ) : (
          <div className="flex flex-wrap gap-2 mb-4">
            {permissionSets.map((psId: string) => (
              <Chip key={psId} size="sm" className="flex items-center gap-1">
                {nameFor(psId)}
                {canUpdate && (
                  <button
                    type="button"
                    onClick={() => handleRemove(psId)}
                    className="ml-1 text-[var(--color-text-secondary)] hover:text-danger transition-colors"
                    aria-label={`${t('TEAMS.PERMISSION_SETS_REMOVE')} ${nameFor(psId)}`}
                  >
                    <X className="w-3 h-3" />
                  </button>
                )}
              </Chip>
            ))}
          </div>
        )}

        {canUpdate && (
          <div className="flex items-end gap-2 mt-2">
            <div className="flex-1">
              <Select
                label={t('TEAMS.PERMISSION_SETS_ADD')}
                items={assignableSets}
                selectedKey={selectedPsId || null}
                onSelectionChange={ignoreCleared((key) => setSelectedPsId(key))}
                placeholder={t('TEAMS.PERMISSION_SET_SELECT_PLACEHOLDER')}
              >
                {(ps) => <SelectItem id={ps.permissionSetId}>{ps.name}</SelectItem>}
              </Select>
            </div>
            <Button
              variant="ghost"
              size="sm"
              onPress={handleAdd}
              // Icon-only: without a name a screen reader announces nothing.
              aria-label={t('TEAMS.PERMISSION_SETS_ADD')}
              isDisabled={!selectedPsId.trim()}
              isPending={assignPs.isPending}
            >
              <Plus className="w-4 h-4" />
            </Button>
          </div>
        )}
      </Surface.Body>
    </Surface>
  );
}
