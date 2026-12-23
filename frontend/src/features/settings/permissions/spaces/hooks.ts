/**
 * Hooks for the Assign screen: the Space's set, who holds it, and how big their tokens get.
 */
import { useContext, useMemo } from 'react';
import { useQueries, useQuery } from '@tanstack/react-query';
import { UserContext } from '@/authorization';
import { scopeGranted } from '@/authorization/utils/spaceAccess';
import { api, type ApiItemsResponse, type ApiResponse } from '@/shared/api';
import type { PermissionSet } from '../types';
import { fetchActiveSets } from './api';
import { fetchMemberRoles, memberScopes } from './memberSize';
import { pickSpaceSet } from './spaceSet';
import { claimBytes, sizeState, type SizeState } from './tokenSize';

/**
 * What the server asks for on the routes the screen calls: list and read sets
 * (`permissions:list`, `permissions:read`), create one (`permissions:create`), assign and
 * unassign (`permissions.assignments:add`, `permissions.assignments:remove`), per
 * `ROUTE_PERMISSIONS` in the custom authorizer. The server refuses a caller who lacks any of
 * them; this only hides the screen.
 */
export const ASSIGN_SCREEN_PERMISSIONS = [
  'permissions:list',
  'permissions:read',
  'permissions:create',
  'permissions.assignments:add',
  'permissions.assignments:remove',
] as const;

export function useCanAssignSpaces(): boolean {
  const scopes = useContext(UserContext)?.scopes;
  return ASSIGN_SCREEN_PERMISSIONS.every((p) => scopeGranted(scopes ?? [], p));
}

const keys = {
  sets: ['spaceAssign', 'sets'] as const,
  direct: (setIds: string) => ['spaceAssign', 'direct', setIds] as const,
};

function useActiveSets() {
  return useQuery({ queryKey: keys.sets, queryFn: fetchActiveSets, staleTime: 15 * 1000 });
}

/** The set that grants only the Space's entry permission, or null when none exists yet. */
export function useSpaceSet(spaceId: string) {
  const query = useActiveSets();
  const set = useMemo(
    () => (query.data ? pickSpaceSet(query.data, spaceId) : null),
    [query.data, spaceId]
  );
  return { set, isLoading: query.isLoading, isError: query.isError };
}

export interface MemberSize {
  userId: string;
  bytes: number;
  state: SizeState;
}

/** Who holds which set directly, from each set's user list. One read per set. */
function useDirectIndex(sets: readonly PermissionSet[] | undefined) {
  const ids = useMemo(() => (sets ?? []).map((s) => s.permissionSetId).sort(), [sets]);
  return useQuery({
    enabled: sets !== undefined,
    queryKey: keys.direct(ids.join(',')),
    staleTime: 15 * 1000,
    queryFn: async () => {
      const index = new Map<string, string[]>();
      await Promise.all(
        ids.map(async (id) => {
          const response = await api.get<ApiResponse<{ users: string[] }>>(
            `permissions/${id}/users`
          );
          for (const userId of response.data.users ?? []) {
            index.set(userId, [...(index.get(userId) ?? []), id]);
          }
        })
      );
      return index;
    },
  });
}

/** Each member's role, for the baseline of their token. A refused read is reported, not hidden. */
function useMemberRoles() {
  const tenantId = useContext(UserContext)?.tenantId;
  return useQuery({
    enabled: !!tenantId,
    queryKey: ['spaceAssign', 'roles', tenantId],
    queryFn: () => fetchMemberRoles(tenantId as string),
    staleTime: 15 * 1000,
    retry: false,
  });
}

export interface MemberSizes {
  isLoading: boolean;
  sizes: MemberSize[];
  /** Users whose size could not be read. */
  failed: string[];
  /** True when the roles could not be read, so every member was measured as an Editor. */
  rolesAssumed: boolean;
}

/** Token size of each user once `spaceId` is theirs. */
export function useMemberSizes(spaceId: string, userIds: readonly string[]): MemberSizes {
  const setsQuery = useActiveSets();
  const direct = useDirectIndex(setsQuery.data);
  const roles = useMemberRoles();
  const byId = useMemo(
    () => new Map((setsQuery.data ?? []).map((s) => [s.permissionSetId, s] as const)),
    [setsQuery.data]
  );
  const rolesSettled = !roles.isLoading;
  const ready = !!setsQuery.data && !!direct.data && rolesSettled;
  const results = useQueries({
    queries: userIds.map((userId) => ({
      enabled: ready,
      queryKey: ['spaceAssign', 'size', spaceId, userId, direct.dataUpdatedAt, roles.dataUpdatedAt],
      staleTime: 15 * 1000,
      retry: false,
      queryFn: async (): Promise<MemberSize> => {
        const scopes = await memberScopes(userId, {
          sets: byId,
          directSetIds: direct.data?.get(userId) ?? [],
          spaceId,
          role: roles.data?.get(userId),
        });
        const bytes = claimBytes(scopes);
        return { userId, bytes, state: sizeState(bytes) };
      },
    })),
  });
  // A failed set list or direct index fails everyone: say so for each person asked about.
  const baseFailed = setsQuery.isError || direct.isError;
  return {
    isLoading: !baseFailed && (!ready || results.some((r) => r.isLoading)),
    sizes: baseFailed ? [] : results.flatMap((r) => (r.data ? [r.data] : [])),
    failed: baseFailed ? [...userIds] : userIds.filter((_, i) => results[i]?.isError),
    rolesAssumed: roles.isError,
  };
}

/** Members of each team, for teams that are assigned or about to be. `failed`: teams not read. */
export function useTeamMemberIds(teamIds: readonly string[]) {
  const results = useQueries({
    queries: teamIds.map((teamId) => ({
      queryKey: ['spaceAssign', 'members', teamId],
      staleTime: 15 * 1000,
      retry: false,
      queryFn: async () => {
        const response = await api.get<ApiItemsResponse<{ userId: string }>>(
          `teams/${encodeURIComponent(teamId)}/members`
        );
        return response.data.items.map((m) => m.userId);
      },
    })),
  });
  const ids = [...new Set(results.flatMap((r) => r.data ?? []))];
  const failed = teamIds.filter((_, i) => results[i]?.isError);
  return { ids, failed };
}
