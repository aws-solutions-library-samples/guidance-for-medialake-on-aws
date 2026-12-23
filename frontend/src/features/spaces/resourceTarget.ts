/**
 * Feeds the resolver (resource.ts) with what the signed-in user can open: the openable Spaces,
 * their manifests (for `handles`; the manifest only, never a Space's code) and the last-used
 * Space.
 */
import { useQueries } from '@tanstack/react-query';
import { useOpenableSpaces } from './openable';
import { useLastUsedSpace } from './preferences';
import { spaceRegistry, type SpaceRegistry } from './registry';
import { resolveResource, type ResourceRef, type ResourceTarget } from './resource';

export function useResourceTarget(
  resource: ResourceRef,
  registry: SpaceRegistry = spaceRegistry
): { pending: boolean; target: ResourceTarget } {
  const openable = useOpenableSpaces();
  const lastUsed = useLastUsedSpace();
  const manifests = useQueries({
    queries: openable.map((id) => ({
      queryKey: ['space-manifest', id],
      queryFn: () => registry.manifest(id),
      staleTime: Infinity,
      retry: false,
    })),
  });
  // The last-used read decides only when several Spaces compete; a failed read counts as none.
  const pending = manifests.some((m) => m.isPending) || (openable.length > 1 && lastUsed.isLoading);
  if (pending) return { pending, target: null };
  return {
    pending,
    target: resolveResource(resource.kind, {
      openable,
      manifests: manifests.flatMap((m) => (m.data ? [m.data] : [])),
      lastUsed: lastUsed.value ?? null,
    }),
  };
}
