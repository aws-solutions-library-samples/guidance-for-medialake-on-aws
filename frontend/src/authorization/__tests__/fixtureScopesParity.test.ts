/**
 * Fixture scopes must be scopes the backend can issue.
 *
 * The persona fixtures used to grant `workflows:read` / `workflows:update` /
 * `workflows:*`. No backend resource is called `workflows` — the pipelines
 * API, its system permission sets and the edge route table all speak
 * `pipelines` — yet every authorization test passed, because a dead
 * `workflows: 'Workflow'` mapping made the phantom grant light up the
 * `Workflow` subject. The real Viewer, whose token carries `pipelines:read`,
 * saw "Access Denied" on the whole Workflows area in a deployed environment.
 *
 * This guard reads the backend's authoritative resource vocabulary
 * (`RESOURCES` in `shared_utilities/permissions.py`) and fails when a scope
 * used by the fixtures, or a resource mapped to a subject, names something the
 * backend does not know. It cannot prove the mirror is right, but it stops
 * the mirror from being tested against grants that cannot exist.
 */

import { describe, it, expect } from 'vitest';
import * as fs from 'fs';
import * as path from 'path';
import { fileURLToPath } from 'url';
import { RESOURCE_TO_SUBJECT, RESOURCE_SUBJECT_ALIASES } from '../utils/permissionMapping';
import { users } from './fixtures';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
// frontend/src/authorization/__tests__ → repo root is five levels up.
const REPO_ROOT = path.resolve(__dirname, '../../../..');
const PERMISSIONS_PY = path.join(
  REPO_ROOT,
  'layers/shared-utilities/python/shared_utilities/permissions.py'
);

/** Parse the `RESOURCES: set[str] = { "…", … }` literal out of the backend module. */
function backendResources(): Set<string> {
  const source = fs.readFileSync(PERMISSIONS_PY, 'utf8');
  const start = source.indexOf('RESOURCES: set[str] = {');
  expect(start, 'RESOURCES literal not found in permissions.py').toBeGreaterThan(-1);
  const end = source.indexOf('\n}', start);
  const body = source.slice(start, end);
  const names = new Set<string>();
  for (const match of body.matchAll(/^\s+"([a-z][a-z0-9._-]*)",/gm)) names.add(match[1]);
  expect(names.size).toBeGreaterThan(20);
  return names;
}

/** Resources a scope string names, after the backend's own wildcard rules. */
function resourceOf(scope: string): string {
  return scope.slice(0, scope.indexOf(':'));
}

describe('authorization fixtures use real backend resources', () => {
  const backend = backendResources();
  // The bare `*` wildcard and `platform.*`-style hierarchy wildcards are
  // grammar, not resources; `prefix.*` is valid when `prefix` is a resource.
  const isKnown = (resource: string): boolean => {
    if (resource === '*') return true;
    if (resource.endsWith('.*')) return backend.has(resource.slice(0, -2));
    return backend.has(resource);
  };

  /**
   * Mappings the backend cannot satisfy, kept so this guard documents them
   * rather than silently tolerating them. Each is the same defect shape as the
   * `workflows` entry this test was written for: the subject is gated on a
   * resource no grant ever names, so only a `*:*` admin can reach the surface
   * (ApiKey ← `auth.apikeys`,
   * Tenant ← `tenants.display`, Role / Group ← nothing). Remove an entry here
   * when its mapping is fixed; add nothing new. (`audit` was removed when the
   * activity rebuild mapped the real `activity` resource to the Activity
   * subject and retired AuditLog.)
   */
  const KNOWN_PHANTOM_MAPPINGS = new Set(['apikeys', 'groups', 'roles', 'tenants']);

  it('every scope granted to a persona names a backend resource', () => {
    const unknown = new Set<string>();
    for (const user of Object.values(users)) {
      for (const scope of user.scopes) {
        const resource = resourceOf(scope);
        if (!isKnown(resource) && !KNOWN_PHANTOM_MAPPINGS.has(resource)) unknown.add(scope);
      }
    }
    expect(
      [...unknown],
      'fixture scopes with no backend resource — the backend never issues these'
    ).toEqual([]);
  });

  it('every resource mapped to a subject is a backend resource (minus the documented phantoms)', () => {
    const unknown = Object.keys(RESOURCE_TO_SUBJECT).filter(
      (r) => !isKnown(r) && !KNOWN_PHANTOM_MAPPINGS.has(r)
    );
    expect(unknown, 'RESOURCE_TO_SUBJECT entries the backend never grants').toEqual([]);
  });

  it('the phantom allowlist only shrinks', () => {
    const stillPhantom = [...KNOWN_PHANTOM_MAPPINGS].filter((r) => r in RESOURCE_TO_SUBJECT);
    const fixed = [...KNOWN_PHANTOM_MAPPINGS].filter(
      (r) => !(r in RESOURCE_TO_SUBJECT) || isKnown(r)
    );
    expect(fixed, 'remove these from KNOWN_PHANTOM_MAPPINGS — they are no longer phantoms').toEqual(
      []
    );
    expect(stillPhantom.length).toBe(KNOWN_PHANTOM_MAPPINGS.size);
  });

  it('every aliased resource is a backend resource', () => {
    const unknown = Object.keys(RESOURCE_SUBJECT_ALIASES).filter((r) => !isKnown(r));
    expect(unknown).toEqual([]);
  });
});
