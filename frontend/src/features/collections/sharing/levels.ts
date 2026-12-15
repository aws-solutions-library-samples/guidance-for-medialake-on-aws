/**
 * Sharing rules the dialog mirrors from the backend (`domain/grants_service.py`), so it never
 * offers what the API will refuse. The API stays the authority: each refusal is also mapped to
 * a message by `grantErrorKey`.
 */

import { GRANT_LEVELS, type AccessLevel, type GrantLevel } from '../types';

/** A collection holds at most this many grants (`MAX_GRANTS_PER_COLLECTION`). */
export const MAX_GRANTS = 100;

/** From this many grants on, the dialog warns that the limit is near. */
export const GRANTS_NEAR_LIMIT = 90;

/** A tenant-wide grant is at most editor. */
export const TENANT_WIDE_MAX_LEVEL: GrantLevel = 'editor';

const RANK: Record<GrantLevel, number> = { viewer: 0, contributor: 1, editor: 2, admin: 3 };

/** The levels `mine` may grant: none above their own, and never above admin. */
export function grantableLevels(mine: AccessLevel | null | undefined): GrantLevel[] {
  if (!mine) return [];
  const cap = mine === 'owner' ? RANK.admin : RANK[mine];
  return GRANT_LEVELS.filter((level) => RANK[level] <= cap);
}

export function tenantWideLevels(mine: AccessLevel | null | undefined): GrantLevel[] {
  return grantableLevels(mine).filter((level) => RANK[level] <= RANK[TENANT_WIDE_MAX_LEVEL]);
}

/** The message key (under `SHARING.ERROR`) for a failed grant, owner or inheritance call. */
export function grantErrorKey(error: unknown): string {
  const e = error as { code?: string; status?: number } | null;
  switch (e?.code) {
    case 'GRANT_LIMIT_EXCEEDED':
      return 'SHARING.ERROR.LIMIT';
    case 'TENANT_WIDE_DISABLED':
      return 'SHARING.ERROR.TENANT_DISABLED';
    case 'TENANT_WIDE_LEVEL_TOO_HIGH':
      return 'SHARING.ERROR.TENANT_LEVEL';
    case 'NOT_TEAM_MEMBER':
      return 'SHARING.ERROR.NOT_TEAM_MEMBER';
    case 'VERSION_CONFLICT':
      return 'SHARING.ERROR.CONFLICT';
    case 'OWNER_TRANSFER_NOT_ALLOWED':
      return 'SHARING.ERROR.TRANSFER_NOT_ALLOWED';
    default:
      return e?.status === 403 ? 'SHARING.ERROR.FORBIDDEN' : 'SHARING.ERROR.GENERIC';
  }
}
