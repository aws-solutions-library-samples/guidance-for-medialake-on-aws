/**
 * The scopes a member's token would carry once a Space is given to them.
 *
 * Built from what the existing routes expose: the member's role (`GET /tenants/<id>/members`,
 * gated by `members:read`), the sets assigned to the member, the sets of the member's Teams,
 * and the Space's entry grant. The role is the baseline the token starts from: viewer and
 * editor take their system set, admin is the tenant wildcard, none is nothing.
 * When the role is not known (the members read failed, or the member is not in it) the member
 * is measured as an Editor, the largest baseline that is not a wildcard, and the screen says so.
 */
import { api, type ApiItemsResponse, type ApiListResponse, type ApiResponse } from '@/shared/api';
import type { PermissionSet } from '../types';
import { spaceEntryPermission } from './spaceSet';

export const ASSUMED_ROLE_SET_ID = 'system-editor';
const ROLE_SET_IDS: Record<string, string> = {
  viewer: 'system-viewer',
  editor: 'system-editor',
};
const TENANT_WILDCARD = '*:*';

/** shortcut: 10 pages of 100 members. A larger tenant has the rest measured as Editors. */
const MAX_MEMBER_PAGES = 10;

const granted = (ps: PermissionSet | undefined): string[] =>
  ps ? Object.entries(ps.permissions).flatMap(([key, on]) => (on ? [key] : [])) : [];

/** userId -> role, for every member of the tenant. Rejects when the read is refused. */
export async function fetchMemberRoles(tenantId: string): Promise<Map<string, string>> {
  const roles = new Map<string, string>();
  let cursor: string | undefined;
  for (let page = 0; page < MAX_MEMBER_PAGES; page += 1) {
    const params = new URLSearchParams({ pageSize: '100' });
    if (cursor) params.set('cursor', cursor);
    const response = await api.get<ApiListResponse<{ userId: string; role: string }>>(
      `tenants/${encodeURIComponent(tenantId)}/members?${params.toString()}`
    );
    for (const member of response.data.items) roles.set(member.userId, member.role);
    const { hasMore, nextCursor } = response.data.pagination;
    cursor = hasMore ? (nextCursor ?? undefined) : undefined;
    if (!cursor) break;
  }
  return roles;
}

/** The scopes a role gives before any Team or direct set. `undefined` is an unknown role. */
export function roleScopes(
  role: string | undefined,
  sets: ReadonlyMap<string, PermissionSet>
): string[] {
  if (role === 'admin') return [TENANT_WILDCARD];
  if (role === 'none') return [];
  return granted(sets.get(ROLE_SET_IDS[role ?? ''] ?? ASSUMED_ROLE_SET_ID));
}

export async function fetchMemberTeamSetIds(userId: string): Promise<string[]> {
  const teams = await api.get<ApiItemsResponse<{ teamId: string }>>(
    `teams?memberId=${encodeURIComponent(userId)}`
  );
  const lists = await Promise.all(
    teams.data.items.map(async (team) => {
      const response = await api.get<ApiResponse<{ permissionSetIds: string[] }>>(
        `permissions/teams/${encodeURIComponent(team.teamId)}/sets`
      );
      return response.data.permissionSetIds ?? [];
    })
  );
  return lists.flat();
}

export async function memberScopes(
  userId: string,
  input: {
    sets: ReadonlyMap<string, PermissionSet>;
    directSetIds: readonly string[];
    spaceId: string;
    /** The member's role; leave out when it is not known. */
    role?: string;
  }
): Promise<string[]> {
  const teamSetIds = await fetchMemberTeamSetIds(userId);
  const scopes = new Set<string>([
    spaceEntryPermission(input.spaceId),
    ...roleScopes(input.role, input.sets),
  ]);
  for (const id of new Set([...input.directSetIds, ...teamSetIds])) {
    for (const scope of granted(input.sets.get(id))) scopes.add(scope);
  }
  return [...scopes];
}
