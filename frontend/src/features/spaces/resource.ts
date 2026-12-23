/**
 * The resource resolver (requirement 6).
 *
 * A root resource address (an asset, a collection, an entity) names no Space. It opens in the
 * user's last-used Space that handles that kind, else in Library, else in Console. A link into
 * a Space the user cannot open resolves the same way. Pure functions: `useResourceTarget`
 * (resourceTarget.ts) feeds them, and Console's gate and `openIn` apply them.
 */
import { CONSOLE_SPACE_ID } from './paths';
import type { SpaceHandle } from './types';

export type ResourceKind = 'asset' | 'collection' | 'entity';

export interface ResourceRef {
  kind: ResourceKind;
  id: string;
}

export const LIBRARY_SPACE_ID = 'library';

// Case-insensitive, with an optional trailing slash, as the router matches. A last segment
// that is a page of its own (not an id) is listed per kind.
const ROOT: readonly { kind: ResourceKind; pattern: RegExp; reserved: readonly string[] }[] = [
  { kind: 'asset', pattern: /^\/assets\/([^/]+)\/?$/i, reserved: ['duplicate-review'] },
  {
    kind: 'collection',
    pattern: /^\/collections\/([^/]+)\/?$/i,
    reserved: ['types', 'orphaned'],
  },
  { kind: 'entity', pattern: /^\/metadata\/entities\/([^/]+)\/?$/i, reserved: [] },
];

// The same three below a Space prefix: `assets/<id>`, `collections/<id>`, `entities/<id>`.
const BELOW_SPACE: readonly { kind: ResourceKind; pattern: RegExp }[] = [
  { kind: 'asset', pattern: /^assets\/([^/]+)\/?$/i },
  { kind: 'collection', pattern: /^collections\/([^/]+)\/?$/i },
  { kind: 'entity', pattern: /^(?:metadata\/)?entities\/([^/]+)\/?$/i },
];

function decode(segment: string): string | null {
  try {
    return decodeURIComponent(segment);
  } catch {
    return null;
  }
}

/** The resource a root address names (`/assets/<id>`), or null for any other address. */
export function resourceFromRootPath(pathname: string): ResourceRef | null {
  for (const { kind, pattern, reserved } of ROOT) {
    const m = pattern.exec(pathname);
    if (!m) continue;
    if (reserved.includes(m[1].toLowerCase())) return null;
    const id = decode(m[1]);
    return id ? { kind, id } : null;
  }
  return null;
}

/** The resource the path below a Space prefix names (`assets/<id>`), or null. */
export function resourceFromSubpath(subpath: string): ResourceRef | null {
  for (const { kind, pattern } of BELOW_SPACE) {
    const m = pattern.exec(subpath.replace(/^\/+/, ''));
    if (!m) continue;
    const id = decode(m[1]);
    return id ? { kind, id } : null;
  }
  return null;
}

export interface ResolveInput {
  /** The Spaces the user can open (ids). */
  openable: readonly string[];
  /** Manifests of those Spaces, for their `handles`. */
  manifests: readonly { id: string; handles: readonly SpaceHandle[] }[];
  lastUsed?: string | null;
}

export type ResourceTarget = { spaceId: string; route: string } | null;

function handlerOf(input: ResolveInput, kind: ResourceKind, spaceId: string) {
  if (!input.openable.includes(spaceId)) return null;
  const manifest = input.manifests.find((m) => m.id === spaceId);
  return manifest?.handles.find((h) => h.kind === kind) ?? null;
}

/**
 * Where `kind` opens: `preferred` when given, openable and handling it; else the last-used
 * Space that handles it; else Library; else Console; else nowhere (null).
 */
export function resolveResource(
  kind: ResourceKind,
  input: ResolveInput,
  preferred?: string
): ResourceTarget {
  for (const spaceId of [preferred, input.lastUsed, LIBRARY_SPACE_ID, CONSOLE_SPACE_ID]) {
    if (!spaceId) continue;
    const handler = handlerOf(input, kind, spaceId);
    if (handler) return { spaceId, route: handler.route };
  }
  return null;
}

const PARAM = /\$[A-Za-z_]\w*/;

/** The address of a resource in a handler route (`/s/library/assets/$assetId`). */
export function resourceHref(route: string, id: string): string {
  return route.replace(PARAM, encodeURIComponent(id));
}
