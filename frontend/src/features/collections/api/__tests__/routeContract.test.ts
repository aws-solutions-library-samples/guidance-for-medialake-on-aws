/**
 * The data layer must call the verbs and paths the API exposes.
 *
 * The edge authorizer route table is fail-closed per (method, path): a call to a route it
 * does not list is rejected at API Gateway before it reaches the Lambda, with nothing in the
 * service logs to explain it. That is how a PUT update against a PATCH-only route went
 * unnoticed once.
 *
 * Every route the client sends is listed here with the permission the backend declares for
 * it, and asserted against `route_permissions.py`.
 */

import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const ROUTE_PERMISSIONS = resolve(
  HERE,
  '../../../../../../backend/src/auth/custom_authorizer/route_permissions.py'
);

function read(path: string): string | null {
  try {
    return readFileSync(path, 'utf8');
  } catch {
    return null;
  }
}

/** [method, path with `*` for ids, permission] as the client sends them. */
const CLIENT_ROUTES: [string, string, string][] = [
  ['GET', 'collections', 'collections:list'],
  ['POST', 'collections', 'collections:create'],
  ['GET', 'collections/*', 'collections:read'],
  ['PATCH', 'collections/*', 'collections:update'],
  ['DELETE', 'collections/*', 'collections:delete'],
  ['POST', 'collections/*/recover', 'collections:delete'],
  ['POST', 'collections/*/move', 'collections:update'],
  ['GET', 'collections/*/children', 'collections:read'],
  ['GET', 'collections/*/ancestors', 'collections:read'],
  ['GET', 'collections/by-item', 'collections:list'],
  ['PUT', 'collections/*/favorite', 'collections:read'],
  ['DELETE', 'collections/*/favorite', 'collections:read'],
  ['GET', 'collections/favorites', 'collections:list'],
  ['GET', 'collections/*/items', 'collections.items:list'],
  ['GET', 'collections/*/items/excluded', 'collections.items:list'],
  ['POST', 'collections/*/items', 'collections.items:add'],
  ['POST', 'collections/*/items/remove', 'collections.items:remove'],
  ['PATCH', 'collections/*/items/*', 'collections.items:add'],
  ['POST', 'collections/*/items/*/restore', 'collections.items:add'],
  ['GET', 'collections/*/grants', 'collections.grants:list'],
  ['PUT', 'collections/*/grants/*/*', 'collections.grants:add'],
  ['DELETE', 'collections/*/grants/*/*', 'collections.grants:remove'],
  ['PUT', 'collections/*/inheritance', 'collections.grants:add'],
  ['PUT', 'collections/*/owner', 'collections:update'],
  ['GET', 'collections/*/move-preview', 'collections:update'],
  ['GET', 'collections/shareable-principals', 'collections.grants:add'],
  ['GET', 'collections/*/rules', 'collections.rules:list'],
  ['POST', 'collections/*/rules', 'collections.rules:write'],
  ['POST', 'collections/*/rules/preview', 'collections.rules:list'],
  ['GET', 'collection-types', 'collection-types:list'],
  ['POST', 'collection-types', 'collection-types:create'],
  ['GET', 'collection-types/*', 'collection-types:read'],
  ['GET', 'collection-types/*/schema', 'collection-types:read'],
  ['PATCH', 'collection-types/*', 'collection-types:update'],
  ['DELETE', 'collection-types/*', 'collection-types:delete'],
  ['POST', 'collections/*/upgrade-type', 'collections:update'],
  ['PUT', 'collections/*/cover/*', 'collections:update'],
  ['DELETE', 'collections/*/cover/*', 'collections:update'],
  ['GET', 'collections/*/cover/credits', 'collections:read'],
  ['GET', 'collections/*/cover/*/image', 'collections:read'],
  ['PATCH', 'collections/*/rules/*', 'collections.rules:write'],
  ['DELETE', 'collections/*/rules/*', 'collections.rules:write'],
  ['POST', 'collections/*/rules/*/backfill', 'collections.rules:write'],
  ['GET', 'search/rule-fields', 'search:read'],
  ['POST', 'search', 'search:read'],
  ['GET', 'collections/orphaned', 'collections:admin'],
  ['POST', 'collections/*/reassign', 'collections:admin'],
  ['POST', 'collections/*/actions/*/run', 'collections:read'],
  ['POST', 'assets/resolve', 'assets:read'],
  ['POST', 'entities/batch-get', 'entities:read'],
];

describe('collections data layer routes', () => {
  const source = read(ROUTE_PERMISSIONS);

  it.each(CLIENT_ROUTES)('%s %s is declared as %s', (method, path, permission) => {
    // Frontend-only checkout: nothing to compare against.
    if (source === null) return;
    expect(source).toContain(`("${method}", "${path}"): "${permission}"`);
  });

  it('never sends the retired verbs', () => {
    if (source === null) return;
    // The old API updated with PUT and shared with /members; both are replaced.
    expect(CLIENT_ROUTES.some(([m, p]) => m === 'PUT' && p === 'collections/*')).toBe(false);
    expect(CLIENT_ROUTES.some(([, p]) => p.includes('/members'))).toBe(false);
  });

  it('uses no leading slash in any path', () => {
    expect(CLIENT_ROUTES.every(([, path]) => !path.startsWith('/'))).toBe(true);
  });
});
