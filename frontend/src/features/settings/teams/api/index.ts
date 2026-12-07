/**
 * Teams API Module
 *
 * Public exports for team data fetching hooks and query keys.
 */

export { teamKeys } from './teamKeys';
export {
  useTeams,
  useInfiniteTeams,
  useTeam,
  useCreateTeam,
  useAssignTeamPermissionSets,
  useUpdateTeam,
  useDeleteTeam,
  useTeamMembers,
  useAddTeamMember,
  useRemoveTeamMember,
  useAvailableUsers,
  useAssignTeamPermissionSet,
  useUnassignTeamPermissionSet,
  useTeamPermissionSets,
  useTeamPermissionSetCounts,
  useTeamAdmins,
  useGrantTeamAdmin,
  useRevokeTeamAdmin,
} from './teamHooks';
