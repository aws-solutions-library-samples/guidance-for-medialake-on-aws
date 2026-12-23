/**
 * Space entry check and Space-scope intersection.
 *
 * Both are ports of the server's matcher (`permissions.py`: `matches_resource`,
 * `permission_granted`, pinned to SCHEMA_VERSION = 1) and, like the rest of this module,
 * are affordance-only: the authorizer on the API stays the enforcement point.
 *
 * - `canOpenSpace(scopes, id)` is the per-Space entry check. It names the Space: the claim
 *   `spaces.agents:open` opens `agents` and nothing else. The tenant wildcard (`*:*`)
 *   opens every Space; the platform wildcard (`platform.*:*`) opens none. There is no shared
 *   "Space" CASL subject, because one would let any entry permission open every Space.
 * - `intersectScopes(user, space)` is the rule for inside a Space: an action is allowed only
 *   when the user's claims AND at least one of the Space's scopes grant it.
 */

/**
 * Same pattern and bounds as `SPACE_ID_PATTERN`, `SPACE_ID_MIN_LENGTH` and
 * `SPACE_ID_MAX_LENGTH` in `shared_utilities/space_manifest.py`, their one source
 * (`spaceIdBounds.test.ts` reads that file).
 */
export const SPACE_ID_PATTERN = '^(?!shell$)[a-z][a-z0-9]*(-[a-z0-9]+)*$';

/**
 * The id the shell stores its own preferences under (the last-used Space). No Space may have
 * it, so `isValidSpaceId('shell')` is false.
 */
export const SHELL_SPACE_ID = 'shell';
export const SPACE_ID_MIN_LENGTH = 2;
export const SPACE_ID_MAX_LENGTH = 32;
const SPACE_ID_RE = new RegExp(SPACE_ID_PATTERN);

export function isValidSpaceId(id: unknown): id is string {
  return (
    typeof id === 'string' &&
    id.length >= SPACE_ID_MIN_LENGTH &&
    id.length <= SPACE_ID_MAX_LENGTH &&
    SPACE_ID_RE.test(id)
  );
}

function isPlatform(resource: string): boolean {
  return resource === 'platform' || resource.startsWith('platform.');
}

/** Port of `matches_resource`. */
export function matchesResource(pattern: string, target: string): boolean {
  if (pattern === '*') return true;
  if (pattern === target) return true;
  if (pattern.endsWith('.*')) {
    const prefix = pattern.slice(0, -2);
    return target === prefix || target.startsWith(`${prefix}.`);
  }
  return false;
}

function split(scope: string): [string, string] | null {
  const i = scope.indexOf(':');
  return i === -1 ? null : [scope.slice(0, i), scope.slice(i + 1)];
}

/** Port of `permission_granted`, including the platform carve-out. */
export function scopeGranted(granted: readonly string[], required: string): boolean {
  const req = split(required);
  if (!req) return false;
  const [requiredResource, requiredAction] = req;
  const requiredIsPlatform = isPlatform(requiredResource);
  for (const scope of granted) {
    const parts = split(scope ?? '');
    if (!parts) continue;
    const [resource, action] = parts;
    if (requiredIsPlatform && resource === '*') continue;
    if (action !== requiredAction && action !== '*') continue;
    if (matchesResource(resource, requiredResource)) return true;
  }
  return false;
}

/**
 * The Space's scopes the claims do not grant, in the Space's order.
 *
 * shortcut: a Space scope with a wildcard action (`chat:*`) or a wildcard resource
 * (`assets.*:read`) counts as missing unless the claims hold that exact wildcard, so a user who
 * holds part of it is listed as missing it and sees a notice, while the ability still keeps the
 * part they hold. It never grants what the user lacks. No first-party Space declares such a
 * scope; revisit with the first that does (compare `intersectScopes`).
 */
export function missingScopes(
  claims: readonly string[] | undefined,
  spaceScopes: readonly string[]
): string[] {
  return spaceScopes.filter((scope) => !scopeGranted(claims ?? [], scope));
}

/**
 * True when the claims grant `spaces.<id>:open`. An id that is not a well-formed Space id
 * never opens anything: it is refused before a permission string is built from it, so an id
 * such as `agents.x`, `../x`, `Agents` or `%61gents` cannot name another resource.
 */
export function canOpenSpace(scopes: readonly string[] | undefined, spaceId: unknown): boolean {
  if (!isValidSpaceId(spaceId)) return false;
  return scopeGranted(scopes ?? [], `spaces.${spaceId}:open`);
}

function narrowerResource(a: string, b: string): string | null {
  if (a === b) return a;
  // A bare `*` never grants the platform plane, so it cannot widen into it either.
  if (a === '*' && !isPlatform(b)) return b;
  if (b === '*' && !isPlatform(a)) return a;
  if (a === '*' || b === '*') return null;
  if (matchesResource(a, b)) return b;
  if (matchesResource(b, a)) return a;
  return null;
}

function narrowerAction(a: string, b: string): string | null {
  if (a === b) return a;
  if (a === '*') return b;
  if (b === '*') return a;
  return null;
}

/**
 * The scopes both lists grant: for every pair, the narrower of the two when one covers the
 * other. An action on a resource is granted by the result exactly when it is granted by
 * both inputs, so wildcards on either side are handled without merging the lists.
 */
export function intersectScopes(a: readonly string[], b: readonly string[]): string[] {
  const out = new Set<string>();
  for (const x of a) {
    const px = split(x);
    if (!px) continue;
    for (const y of b) {
      const py = split(y);
      if (!py) continue;
      const resource = narrowerResource(px[0], py[0]);
      const action = narrowerAction(px[1], py[1]);
      if (resource !== null && action !== null) out.add(`${resource}:${action}`);
    }
  }
  return [...out].sort();
}
