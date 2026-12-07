/**
 * Team API Hooks
 *
 * CRUD hooks generated via createResourceHooks factory,
 * plus custom hooks for team member sub-resources.
 */

import { useQuery, useQueries, useMutation, useQueryClient } from '@tanstack/react-query';
import { createResourceHooks, api, type ApiResponse, type ApiItemsResponse } from '@/shared/api';
import type { Team, TeamMember, CreateTeamInput, UpdateTeamInput, TeamFilters } from '../types';
import { teamKeys } from './teamKeys';

// CRUD hooks via factory

const teamHooks = createResourceHooks<Team, CreateTeamInput, UpdateTeamInput, TeamFilters>({
  name: 'Team',
  basePath: 'teams',
  keys: teamKeys,
  keyField: 'teamId',
});

export const useTeams = teamHooks.useList;
export const useInfiniteTeams = teamHooks.useInfiniteList;
export const useTeam = teamHooks.useDetail;
export const useCreateTeam = teamHooks.useCreate;
export const useUpdateTeam = teamHooks.useUpdate;
export const useDeleteTeam = teamHooks.useDelete;

// Custom member hooks

export function useTeamMembers(teamId: string) {
  return useQuery({
    queryKey: teamKeys.custom('members', teamId),
    queryFn: async () => {
      const response = await api.get<ApiItemsResponse<TeamMember>>(`teams/${teamId}/members`);
      return response.data.items;
    },
    enabled: !!teamId,
  });
}

export function useAddTeamMember(teamId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (input: {
      userId: string;
      email?: string;
      givenName?: string;
      familyName?: string;
    }) => {
      const response = await api.post<ApiResponse<TeamMember>>(`teams/${teamId}/members`, input);
      return response.data;
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: teamKeys.custom('members', teamId) });
      void queryClient.invalidateQueries({ queryKey: teamKeys.detail(teamId) });
      void queryClient.invalidateQueries({ queryKey: teamKeys.lists() });
    },
  });
}

export function useRemoveTeamMember(teamId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (userId: string) => {
      await api.delete(`teams/${teamId}/members/${userId}`);
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: teamKeys.custom('members', teamId) });
      void queryClient.invalidateQueries({ queryKey: teamKeys.detail(teamId) });
    },
  });
}

// Available users (cross-service)

export function useAvailableUsers() {
  return useQuery({
    queryKey: teamKeys.custom('available-users'),
    queryFn: async () => {
      type AvailableUser = {
        userId: string;
        email: string;
        givenName: string;
        familyName: string;
      };
      const response =
        await api.get<ApiResponse<AvailableUser[] | { items: AvailableUser[] }>>(
          'teams/available-users'
        );
      // The endpoint returns the paginated envelope { data: { items: [...] } }.
      // Tolerate the older bare-array and top-level-array shapes too.
      const data = (response as { data?: unknown })?.data;
      if (Array.isArray(data)) return data as AvailableUser[];
      if (data && Array.isArray((data as { items?: unknown }).items)) {
        return (data as { items: AvailableUser[] }).items;
      }
      if (Array.isArray(response)) return response as AvailableUser[];
      return [] as AvailableUser[];
    },
  });
}

/**
 * Assign a permission set to a team via the GUARDED permissions
 * endpoint `POST /permissions/{psId}/teams` — the single assignment path that
 * enforces the platform self-escalation guard (a tenant admin cannot assign a
 * platform-scoped set to a team). `teamName` == the team id (the Cognito
 * group name). Replaces the old direct team-record `assignedPermissionSets` write.
 */
export function useAssignTeamPermissionSet(teamId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (permissionSetId: string) => {
      await api.post(`permissions/${permissionSetId}/teams`, { team_name: teamId });
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: teamKeys.detail(teamId) });
      void queryClient.invalidateQueries({ queryKey: teamKeys.custom('permission-sets', teamId) });
    },
  });
}

/**
 * Assign several permission sets to a team that has just been created, each through
 * the same guarded endpoint as `useAssignTeamPermissionSet`. The team id is not known
 * until the create call returns, so this takes it as an argument instead of binding
 * it up front. Sets are assigned one at a time (the guard is per assignment) and
 * the ids that failed are returned rather than thrown, so the caller can tell the
 * admin exactly what still needs doing — the team itself exists either way.
 */
export function useAssignTeamPermissionSets() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({
      teamId,
      permissionSetIds,
    }: {
      teamId: string;
      permissionSetIds: string[];
    }): Promise<{ failed: string[] }> => {
      const failed: string[] = [];
      for (const permissionSetId of permissionSetIds) {
        try {
          await api.post(`permissions/${permissionSetId}/teams`, { team_name: teamId });
        } catch {
          failed.push(permissionSetId);
        }
      }
      void queryClient.invalidateQueries({ queryKey: teamKeys.detail(teamId) });
      void queryClient.invalidateQueries({ queryKey: teamKeys.custom('permission-sets', teamId) });
      return { failed };
    },
  });
}

/** Unassign a permission set from a team via `DELETE /permissions/{psId}/teams/{teamId}`. */
export function useUnassignTeamPermissionSet(teamId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (permissionSetId: string) => {
      await api.delete(`permissions/${permissionSetId}/teams/${teamId}`);
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: teamKeys.detail(teamId) });
      void queryClient.invalidateQueries({ queryKey: teamKeys.custom('permission-sets', teamId) });
    },
  });
}

// Per-team administration — ABAC grant/revoke/list

/** List the user ids holding a per-team admin grant for a team. */
export function useTeamAdmins(teamId: string) {
  return useQuery({
    queryKey: teamKeys.custom('admins', teamId),
    queryFn: async () => {
      const response = await api.get<ApiResponse<{ admins: string[] }>>(`teams/${teamId}/admins`);
      return response.data?.admins ?? [];
    },
    enabled: !!teamId,
  });
}

/** Grant a user per-team admin (tenant-admin only; enforced server-side). */
export function useGrantTeamAdmin(teamId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (userId: string) => {
      await api.post(`teams/${teamId}/admins`, { userId });
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: teamKeys.custom('admins', teamId) });
    },
  });
}

/** Revoke a user's per-team admin grant. */
export function useRevokeTeamAdmin(teamId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (userId: string) => {
      await api.delete(`teams/${teamId}/admins/${userId}`);
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: teamKeys.custom('admins', teamId) });
    },
  });
}

/**
 * The AUTHORITATIVE permission sets assigned to a team, read from the permissions
 * domain's reverse lookup (`GET /permissions/teams/{teamId}/sets`) — the
 * `TEAM_PS_ASSIGNMENT` records the guarded assignment path actually writes. The
 * teams-table `assignedPermissionSets` column is stale legacy metadata that the
 * guarded path no longer updates, so DON'T read it for the assigned-sets UI.
 */
export function useTeamPermissionSets(teamId: string) {
  return useQuery({
    queryKey: teamKeys.custom('permission-sets', teamId),
    queryFn: async () => {
      const response = await api.get<ApiResponse<{ permissionSetIds: string[] }>>(
        `permissions/teams/${teamId}/sets`
      );
      return response.data?.permissionSetIds ?? [];
    },
    enabled: !!teamId,
  });
}

/**
 * Authoritative permission-set COUNTS for many teams at once, keyed by team id.
 *
 * The teams grid used to show `team.assignedPermissionSets.length`, but that
 * teams-table column is stale legacy metadata the guarded assignment path no
 * longer writes — so the grid disagreed with the team-detail panel (which reads
 * the reverse lookup). This fans out one `GET /permissions/teams/{id}/sets` per
 * team and returns a `Map<teamId, count>` plus an `isLoading` flag. Callers fall
 * back to the stale column only while a team's authoritative count is loading.
 *
 * Uses its OWN query key (`permission-set-count`), distinct from
 * {@link useTeamPermissionSets}'s `permission-sets` key, so grid-count queries
 * never share a cache entry with the detail-panel query — sharing a key made
 * React Query dedupe entries and misalign counts onto the wrong rows.
 */
export function useTeamPermissionSetCounts(teamIds: string[]) {
  // Each query returns { teamId, count } so the teamId travels WITH its result.
  // Do NOT rely on positional `results[i] ↔ teamIds[i]` alignment: React Query
  // dedupes queries that share a queryKey, which can misalign indices when
  // multiple rows resolve from the same cache entry — that produced counts
  // landing on the wrong rows. Keying the map from each result's own teamId is
  // alignment-proof.
  return useQueries({
    queries: teamIds.map((teamId) => ({
      queryKey: teamKeys.custom('permission-set-count', teamId),
      queryFn: async (): Promise<{ teamId: string; count: number }> => {
        const response = await api.get<ApiResponse<{ permissionSetIds: string[] }>>(
          `permissions/teams/${teamId}/sets`
        );
        return { teamId, count: response.data?.permissionSetIds?.length ?? 0 };
      },
      enabled: !!teamId,
    })),
    combine: (results) => {
      const countByTeamId = new Map<string, number>();
      for (const r of results) {
        if (r.data) countByTeamId.set(r.data.teamId, r.data.count);
      }
      return {
        countByTeamId,
        isLoading: results.some((r) => r.isLoading),
      };
    },
  });
}
