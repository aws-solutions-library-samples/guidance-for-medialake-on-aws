/**
 * The permission set that grants only `spaces.<id>:open`.
 *
 * A set counts by what it grants, never by its name: a set that carries the name but grants
 * more must not be handed to a Team as "access to one Space".
 */
import { isValidSpaceId } from '@/authorization/utils/spaceAccess';
import type { PermissionSet } from '../types';

export const spaceEntryPermission = (spaceId: string) => `spaces.${spaceId}:open`;

export const spaceSetName = (spaceId: string) => `Space access: ${spaceId}`;

export function isSpaceSet(ps: PermissionSet, spaceId: string): boolean {
  if (!isValidSpaceId(spaceId) || ps.status !== 'active') return false;
  const granted = Object.entries(ps.permissions)
    .filter(([, on]) => on)
    .map(([key]) => key);
  return granted.length === 1 && granted[0] === spaceEntryPermission(spaceId);
}

/**
 * The one set to use when several exist: earliest created, then lowest id. Every browser
 * picks the same one, so a race that made two sets settles on one.
 */
export function pickSpaceSet(
  sets: readonly PermissionSet[],
  spaceId: string
): PermissionSet | null {
  const matches = sets.filter((s) => isSpaceSet(s, spaceId));
  matches.sort(
    (a, b) =>
      a.createdAt.localeCompare(b.createdAt) || a.permissionSetId.localeCompare(b.permissionSetId)
  );
  return matches[0] ?? null;
}
