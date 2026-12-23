/**
 * `openIn(spaceId, resource)`: hand a resource to a Space ("Open in Library").
 *
 * It goes through the resolver (resource.ts): the named Space when the user can open it and it
 * handles the kind, otherwise where the resolver sends a root link of that kind (last-used
 * Space, Library, Console). It never opens a Space the user may not.
 *
 * It is a plain function so an event handler, an agent action or a tab can call it. The shell
 * binds it to the router, the user's claims and the registry while it is mounted
 * (`OpenInHost`); before that, or outside the shell, it throws.
 */
import type { QueryClient } from '@tanstack/react-query';
import { openableSpaces } from './openable';
import { peekLastUsedSpace } from './preferences';
import type { SpaceRegistry } from './registry';
import { resolveResource, resourceHref, type ResourceRef } from './resource';
import type { SpaceManifest } from './types';

export interface OpenInHost {
  navigate: (href: string) => void;
  scopes: readonly string[] | undefined;
  registry: SpaceRegistry;
  queryClient: QueryClient;
}

let host: OpenInHost | null = null;

/** Binds `openIn` to the shell; returns the function that unbinds it. */
export function bindOpenIn(next: OpenInHost): () => void {
  host = next;
  return () => {
    if (host === next) host = null;
  };
}

/**
 * Opens `resource` in `spaceId` through the resolver. Resolves `true` when it navigated, and
 * `false` when the user can open no Space that handles the kind, or the id is empty or a dot
 * segment (nothing happens).
 */
export async function openIn(spaceId: string, resource: ResourceRef): Promise<boolean> {
  const bound = host;
  if (!bound) throw new Error('openIn() is only available inside the shell');
  // An empty id, or one the address would read as a dot segment, names no resource.
  if (resource.id.trim() === '' || resource.id === '.' || resource.id === '..') return false;
  const openable = openableSpaces(bound.registry.ids(), bound.scopes);
  const manifests = (
    await Promise.all(openable.map((id) => bound.registry.manifest(id).catch(() => null)))
  ).filter((m): m is SpaceManifest => m !== null);
  const target = resolveResource(
    resource.kind,
    { openable, manifests, lastUsed: peekLastUsedSpace(bound.queryClient) },
    spaceId
  );
  if (!target) return false;
  bound.navigate(resourceHref(target.route, resource.id));
  return true;
}
