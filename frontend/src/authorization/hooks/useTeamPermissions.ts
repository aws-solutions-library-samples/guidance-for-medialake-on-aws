/**
 * useTeamPermissions Hook
 *
 * Domain-specific hook for Team permission checks.
 * Uses sub-resource subjects (TeamMember, TeamInvitation, TeamQuota).
 */

import { useAbility } from '@casl/react';
import { AbilityContext } from '../ability';
import type { AppAbility } from '../types';

export function useTeamPermissions() {
  const ability = useAbility(AbilityContext) as AppAbility;

  return {
    canRead: ability.can('read', 'Team'),
    canCreate: ability.can('create', 'Team'),
    canUpdate: ability.can('update', 'Team'),
    canDelete: ability.can('delete', 'Team'),
    canAddMember: ability.can('add', 'TeamMember'),
    canRemoveMember: ability.can('remove', 'TeamMember'),
    canInvite: ability.can('create', 'TeamInvitation'),
    canManageQuotas: ability.can('update', 'TeamQuota'),
  };
}
