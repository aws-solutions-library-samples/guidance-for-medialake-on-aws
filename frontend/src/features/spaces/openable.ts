/**
 * Which Spaces the signed-in user can open, and where the landing rule sends them.
 *
 * `openableSpaces` is the registry's ids filtered by the entry check (`canOpenSpace`, the
 * server's matcher). It never opens one Space on another's entry permission.
 */
import { useContext, useMemo } from 'react';
import { UserContext } from '@/authorization';
import { canOpenSpace } from '@/authorization/utils/spaceAccess';
import { landingFor, type Landing } from './landing';
import { useLastUsedSpace } from './preferences';
import { spaceRegistry } from './registry';

export function openableSpaces(ids: readonly string[], scopes: readonly string[] | undefined) {
  return ids.filter((id) => canOpenSpace(scopes, id));
}

/** Ids of the Spaces in this build the user can open, sorted. */
export function useOpenableSpaces(): string[] {
  const user = useContext(UserContext);
  const scopes = user?.scopes;
  return useMemo(() => openableSpaces(spaceRegistry.ids(), scopes), [scopes]);
}

/**
 * The landing rule applied to this user. `pending` while the last-used Space is still being
 * read and the answer depends on it (several Spaces). A failed read counts as no last-used
 * Space, so the user sees the launcher rather than a stuck screen.
 */
export function useLanding(): { pending: boolean; landing: Landing } {
  const openable = useOpenableSpaces();
  const lastUsed = useLastUsedSpace();
  const needsLastUsed = openable.length > 1;
  return {
    pending: needsLastUsed && lastUsed.isLoading,
    landing: landingFor(openable, needsLastUsed ? lastUsed.value : null),
  };
}
