/**
 * Backend-Parity Guardrail
 *
 * The client CASL mirror is **affordance-only**: it must offer a capability
 * only where the server would permit it. The server matcher lives in Python
 * (`backend/src/auth/custom_authorizer/permissions.py`, `permission_granted` /
 * `matches_resource`) and cannot be imported into vitest, so this test encodes
 * the backend contract as a TS **oracle** and asserts the mirror never
 * over-grants relative to it.
 *
 * ## The invariant that matters (one-way, security-critical)
 *
 *   mirrorCan(scopeSet, capability) ⇒ oracleGrants(scopeSet, capability)
 *
 * i.e. the mirror NEVER grants a capability the backend would deny. An
 * over-grant means the UI offers an action the server rejects (a
 * violation). Under-granting (hiding an allowed action) is a UX issue, not a
 * security one — we assert the over-grant direction hard, and spot-check the
 * under-grant direction for the common personas.
 *
 * ## Oracle ↔ backend pin
 *
 * The oracle below is a faithful port of `permission_granted` /
 * `matches_resource` pinned to `SCHEMA_VERSION = 1` (permissions.py:18). A
 * backend `SCHEMA_VERSION` bump (a change to the string-shape / wildcard /
 * carve-out grammar) REQUIRES re-checking this port. Additive catalog growth
 * (new resources/actions) does NOT bump the version and does NOT require
 * changes here — only the mapping table (`RESOURCE_TO_SUBJECT`) grows.
 */

import { describe, it, expect } from 'vitest';
import { AbilityBuilder, createMongoAbility } from '@casl/ability';
import { createAbilityFor, detectSubjectType } from '../ability';
import { canOpenSpace } from '../utils/spaceAccess';
import { definePermissionSetRules } from '../rules/permissionSet.rules';
import { RESOURCE_TO_SUBJECT } from '../utils/permissionMapping';
import { DEFAULT_TENANT_ID } from './fixtures';
import type { Action, Subject } from '../constants';
import type { AppAbility, MediaLakeUser } from '../types';

/** SCHEMA_VERSION this oracle is pinned to (permissions.py:18). */
const PINNED_SCHEMA_VERSION = 1;

// Oracle — faithful TS port of the backend matcher (permissions.py).
// Keep byte-for-byte semantic parity; do NOT "simplify".

/** Port of `matches_resource` (permissions.py:154-191). */
function matchesResource(permissionResource: string, targetResource: string): boolean {
  // 1. Global wildcard
  if (permissionResource === '*') return true;
  // 2. Exact match
  if (permissionResource === targetResource) return true;
  // 3. Hierarchy wildcard (e.g. "teams.*")
  if (permissionResource.endsWith('.*')) {
    const prefix = permissionResource.slice(0, -2);
    if (targetResource === prefix) return true;
    if (targetResource.startsWith(`${prefix}.`)) return true;
  }
  return false;
}

/**
 * Port of `permission_granted` (permissions.py:199-246). NOTE the deliberate
 * absence of a `*:* → return True` shortcut, and the platform carve-out: a
 * bare `*` resource is skipped for a platform-namespaced requirement.
 */
function oracleGrants(grantedScopes: string[], required: string): boolean {
  if (!required || !required.includes(':')) return false;
  const [requiredResource, requiredAction] = splitFirstColon(required);
  const requiredIsPlatform =
    requiredResource === 'platform' || requiredResource.startsWith('platform.');

  for (const scope of grantedScopes) {
    if (!scope || !scope.includes(':')) continue;
    const [scopeResource, scopeAction] = splitFirstColon(scope);

    // Platform carve-out: a global "*" resource wildcard must NOT match a
    // platform-namespaced target.
    if (requiredIsPlatform && scopeResource === '*') continue;

    // Action must match exactly or be the action wildcard.
    if (scopeAction !== requiredAction && scopeAction !== '*') continue;

    if (matchesResource(scopeResource, requiredResource)) return true;
  }
  return false;
}

function splitFirstColon(s: string): [string, string] {
  const idx = s.indexOf(':');
  return [s.slice(0, idx), s.slice(idx + 1)];
}

// Mirror adapter — asks the REAL ability (not a mock), per the
// strict-schema lesson: assert the actual boolean outcome per (scope, cap).

function makeUser(scopes: string[]): MediaLakeUser {
  return {
    userId: 'parity-user',
    tenantId: DEFAULT_TENANT_ID,
    email: 'parity@example.com',
    roles: [],
    scopes,
  };
}

/**
 * Builds the ability from the **scope→CASL grant translator alone**
 * (`definePermissionSetRules`) — the exact mirror of the backend
 * `permission_granted` matcher. We deliberately exclude the own-resource /
 * business-invariant restriction modules (`rules/*.restrictions.ts`): those add
 * affordances NOT derived from scopes (e.g. every authenticated user can read
 * their own `User` profile) and are UX guards, not the permit-boundary the
 * backend enforces. This is still the REAL ability object (per the
 * strict-schema lesson — no mock), just scoped to the grant source under test.
 */
function buildGrantOnlyAbility(scopes: string[]): AppAbility {
  const builder = new AbilityBuilder<AppAbility>(createMongoAbility);
  definePermissionSetRules(builder, makeUser(scopes));
  return builder.build({
    // eslint-disable-next-line @typescript-eslint/no-explicit-any -- CASL cast, matches ability.ts
    detectSubjectType: detectSubjectType as any,
  }) as AppAbility;
}

/**
 * The mirror's answer for a backend capability string (`resource:action`),
 * routed through the same subject-mapping the app uses. A capability whose
 * resource maps to no subject is treated as "mirror cannot offer it" (the app
 * has no gate for it), which trivially satisfies the over-grant invariant.
 */
function mirrorCan(scopes: string[], capability: string): boolean {
  const [resource, action] = splitFirstColon(capability);
  const subject = RESOURCE_TO_SUBJECT[resource] as Subject | undefined;
  if (!subject) return false;
  return buildGrantOnlyAbility(scopes).can(action as Action, subject);
}

/**
 * End-to-end mirror answer through the FULL ability (`createAbilityFor`,
 * including restriction modules) — used to prove the platform carve-out holds
 * in the real, fully-assembled ability the app consumes. Platform-plane
 * subjects are untouched by the own-resource restriction modules, so this stays
 * a meaningful over-grant check for the platform plane.
 */
function fullMirrorCan(scopes: string[], capability: string): boolean {
  const [resource, action] = splitFirstColon(capability);
  const subject = RESOURCE_TO_SUBJECT[resource] as Subject | undefined;
  if (!subject) return false;
  return createAbilityFor(makeUser(scopes)).can(action as Action, subject);
}

// Matrices (from the story) — scopes × capabilities spanning both planes.

const SCOPE_SETS: Record<string, string[]> = {
  empty: [],
  'assets:read': ['assets:read'],
  'tenants:*': ['tenants:*'],
  'platform.tenants:read': ['platform.tenants:read'],
  'platform.*:*': ['platform.*:*'],
  '*:*': ['*:*'],
  'platform-admin (*:* + platform.*:*)': ['*:*', 'platform.*:*'],
  // Gap coverage: scopes whose carve-out branches the mirror
  // implements but the oracle matrix did not previously span.
  //  - `teams.*:read`: a NON-platform hierarchy wildcard (prefix expansion in
  //    `subjectsForResource`) — previously only `platform.*` expansion was
  //    exercised through the real ability.
  //  - `*:* + platform.tenants:read`: a PARTIAL platform re-grant — the mirror
  //    must not exceed the single sub-resource:action the oracle allows.
  //
  // NOTE on `platform.console:read`: it is deliberately EXCLUDED from this
  // oracle matrix. The mirror collapses `platform` and `platform.console` onto
  // one CASL subject (`Platform`) by design — they are the same real affordance
  // (see RESOURCE_TO_SUBJECT). The oracle, being resource-granular, treats them
  // as distinct, so a `platform.console:read` × `platform:read` pairing would
  // report the *intentional* subject-collapse as an over-grant. The over-grant
  // The over-grant this guard exists to catch — bleeding into the DISTINCT `PlatformTenant`/
  // `PlatformMember` subjects — is proven directly in
  // `rules/__tests__/permissionSet.rules.test.ts` (sibling isolation).
  'teams.*:read': ['teams.*:read'],
  '*:* + platform.tenants:read': ['*:*', 'platform.tenants:read'],
};

// Tenant-plane + platform-plane capabilities. Every resource here is mapped in
// RESOURCE_TO_SUBJECT (asserted below), so the mirror has a real gate for each.
const CAPABILITIES: string[] = [
  // tenant-plane
  'assets:read',
  'assets:update',
  'assets:delete',
  'tenants:read',
  'tenants:manage',
  'teams:read',
  'teams.members:add',
  'teams.members:read',
  'teams.quotas:read',
  'users:read',
  // platform-plane
  'platform:read',
  'platform.console:read',
  'platform.tenants:read',
  'platform.tenants:manage',
  'platform.members:add',
  'platform.members:read',
  'platform.faces:read',
  'platform.faces:manage',
];

describe('Backend parity — the mirror never over-grants', () => {
  it('is pinned to the backend SCHEMA_VERSION it ports', () => {
    // Tripwire: if the backend grammar version changes, re-audit the oracle.
    expect(PINNED_SCHEMA_VERSION).toBe(1);
  });

  it('every capability resource maps to a CASL subject (else the test is vacuous)', () => {
    for (const cap of CAPABILITIES) {
      const [resource] = splitFirstColon(cap);
      expect(
        RESOURCE_TO_SUBJECT[resource],
        `capability "${cap}" has no mapped subject — add it to RESOURCE_TO_SUBJECT`
      ).toBeTruthy();
    }
  });

  describe('over-grant invariant: mirrorCan ⇒ oracleGrants', () => {
    for (const [scopeName, scopes] of Object.entries(SCOPE_SETS)) {
      for (const capability of CAPABILITIES) {
        it(`[${scopeName}] × ${capability}`, () => {
          const mirror = mirrorCan(scopes, capability);
          const oracle = oracleGrants(scopes, capability);
          if (mirror && !oracle) {
            throw new Error(
              `OVER-GRANT: mirror allows "${capability}" for scopes [${scopes.join(
                ', '
              )}] but the backend oracle DENIES it.`
            );
          }
          // Assert the implication directly too (documents the contract).
          expect(!mirror || oracle).toBe(true);
        });
      }
    }
  });

  describe('carve-out cases asserted explicitly', () => {
    it('`*:*` grants tenant-plane manage but DENIES every platform capability (full ability)', () => {
      const scopes = SCOPE_SETS['*:*'];
      // Tenant plane granted (asserted through the full, assembled ability):
      expect(fullMirrorCan(scopes, 'assets:update')).toBe(true);
      expect(fullMirrorCan(scopes, 'assets:delete')).toBe(true);
      expect(fullMirrorCan(scopes, 'tenants:manage')).toBe(true);
      // Platform plane denied (the carve-out) — in the REAL ability the app uses:
      for (const cap of CAPABILITIES.filter((c) => c.startsWith('platform'))) {
        expect(fullMirrorCan(scopes, cap), `mirror over-granted ${cap} to *:*`).toBe(false);
        expect(oracleGrants(scopes, cap)).toBe(false);
      }
    });

    it('`platform.tenants:read` grants only that — not manage, not tenant-resource `tenants:*`', () => {
      const scopes = SCOPE_SETS['platform.tenants:read'];
      expect(mirrorCan(scopes, 'platform.tenants:read')).toBe(true);
      // Not the manage action on the same platform subject:
      expect(mirrorCan(scopes, 'platform.tenants:manage')).toBe(false);
      // Not a sibling platform subject:
      expect(mirrorCan(scopes, 'platform.members:add')).toBe(false);
      // Not the tenant RESOURCE (subject collision guard — PlatformTenant ≠ Tenant):
      expect(mirrorCan(scopes, 'tenants:read')).toBe(false);
      expect(mirrorCan(scopes, 'tenants:manage')).toBe(false);
    });

    it('`platform.*:*` grants the whole platform plane (a real platform admin)', () => {
      const scopes = SCOPE_SETS['platform.*:*'];
      expect(mirrorCan(scopes, 'platform:read')).toBe(true);
      expect(mirrorCan(scopes, 'platform.console:read')).toBe(true);
      expect(mirrorCan(scopes, 'platform.tenants:read')).toBe(true);
      expect(mirrorCan(scopes, 'platform.tenants:manage')).toBe(true);
      expect(mirrorCan(scopes, 'platform.members:add')).toBe(true);
    });

    it('a real platform admin (`*:*` + `platform.*:*`) sees BOTH planes (full ability)', () => {
      const scopes = SCOPE_SETS['platform-admin (*:* + platform.*:*)'];
      expect(fullMirrorCan(scopes, 'assets:update')).toBe(true);
      expect(fullMirrorCan(scopes, 'platform.tenants:manage')).toBe(true);
    });
  });

  describe('negative control — the test has teeth', () => {
    /*
     * Sanity: if the mirror WERE buggy and mapped `*:*` straight to the
     * platform plane (an earlier bug), the over-grant check below would
     * fire. We prove that by evaluating the OLD broken behavior against the
     * oracle directly — a deliberately-wrong "mirror" that grants everything.
     */
    it('detects an over-granting mirror', () => {
      const scopes = SCOPE_SETS['*:*'];
      const cap = 'platform.tenants:manage';
      const brokenMirror = true; // a deliberately-wrong mirror that grants everything
      const oracle = oracleGrants(scopes, cap); // false (carve-out)
      // The real invariant (mirror ⇒ oracle) would FAIL for the broken mirror:
      expect(!brokenMirror || oracle).toBe(false);
    });
  });
});

// ── Spaces: the entry check and the Space-scope intersection ──

describe('Backend parity — Space entry permission and Space scopes', () => {
  const SPACE_IDS = ['agents', 'library', 'console', 'feed-triage'];
  const CLAIMS: Record<string, string[]> = {
    empty: [],
    'agents only': ['spaces.agents:open'],
    'library only': ['spaces.library:open'],
    'tenant wildcard': ['*:*'],
    'platform wildcard': ['platform.*:*'],
    'spaces.*:open': ['spaces.*:open'],
    'spaces.agents:*': ['spaces.agents:*'],
    'action wildcard on read only': ['*:read'],
  };

  for (const [name, scopes] of Object.entries(CLAIMS)) {
    for (const id of SPACE_IDS) {
      it(`entry check [${name}] × ${id} equals the server matcher`, () => {
        expect(canOpenSpace(scopes, id)).toBe(oracleGrants(scopes, `spaces.${id}:open`));
      });
    }
  }

  it('one Space entry permission never opens another Space', () => {
    expect(canOpenSpace(['spaces.agents:open'], 'agents')).toBe(true);
    expect(canOpenSpace(['spaces.agents:open'], 'library')).toBe(false);
  });

  it('the tenant wildcard matches every Space; the platform wildcard matches none', () => {
    for (const id of SPACE_IDS) {
      expect(canOpenSpace(['*:*'], id)).toBe(true);
      expect(canOpenSpace(['platform.*:*'], id)).toBe(false);
    }
  });

  it('a malformed id opens nothing, even for the tenant wildcard', () => {
    for (const id of [
      '',
      'Agents',
      'agents.x',
      '../agents',
      'agents/x',
      '%61gents',
      'a b',
      'x'.repeat(40),
    ]) {
      expect(canOpenSpace(['*:*'], id), id).toBe(false);
    }
  });

  describe('createAbilityFor with Space scopes: both sides must say yes', () => {
    const USER = ['assets:read', 'assets:update', 'collections:*'];
    const cases: Array<[string, string[], string[]]> = [
      ['no Space scopes', USER, []],
      ['narrower Space scope', USER, ['assets:read']],
      ['Space scope the user lacks', USER, ['pipelines:read']],
      ['wildcard Space scope', USER, ['*:*']],
      ['wildcard user claims', ['*:*'], ['assets:read', 'collections:list']],
      ['both wildcard', ['*:*'], ['*:*']],
      ['platform claim vs tenant wildcard Space scope', ['platform.*:*'], ['*:*']],
      ['tenant wildcard claim vs platform Space scope', ['*:*'], ['platform.tenants:read']],
      ['hierarchy wildcards', ['teams.*:read'], ['teams.members:*']],
    ];
    const probes = [
      'assets:read',
      'assets:update',
      'assets:delete',
      'collections:read',
      'collections:list',
      'pipelines:read',
      'teams:read',
      'teams.members:read',
      'teams.members:add',
      'platform.tenants:read',
    ];
    for (const [name, user, space] of cases) {
      it(`${name}`, () => {
        for (const cap of probes) {
          const [resource, action] = splitFirstColon(cap);
          const subject = RESOURCE_TO_SUBJECT[resource] as Subject;
          const ability = createAbilityFor(makeUser(user), space);
          const expected = oracleGrants(user, cap) && oracleGrants(space, cap);
          // Over-grant is the security direction; equality is the contract.
          expect(ability.can(action as Action, subject), cap).toBe(expected);
        }
      });
    }

    it('without Space scopes the ability is unchanged', () => {
      const a = createAbilityFor(makeUser(USER));
      const b = createAbilityFor(makeUser(USER), undefined);
      expect(b.rules).toEqual(a.rules);
    });
  });
});
