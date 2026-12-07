/**
 * Property-Based Tests for Permission Set Rules
 *
 * CASL rules reflect scopes
 * For any user with scopes, after definePermissionSetRules(),
 * ability.can(action, subject) returns true for every valid mapped scope.
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import { AbilityBuilder, createMongoAbility } from '@casl/ability';
import type { AppAbility, MediaLakeUser } from '../../types';
import type { Action } from '../../constants';
import { Actions, Subjects } from '../../constants';
import { definePermissionSetRules } from '../permissionSet.rules';
import { RESOURCE_TO_SUBJECT, mapBackendPermission } from '../../utils/permissionMapping';

const knownResources = Object.keys(RESOURCE_TO_SUBJECT);

function abilityFromScopes(scopes: string[]): AppAbility {
  const user = makeUser(scopes);
  const builder = new AbilityBuilder<AppAbility>(createMongoAbility);
  definePermissionSetRules(builder, user);
  return builder.build();
}

function makeUser(scopes: string[]): MediaLakeUser {
  return {
    userId: 'test-user',
    tenantId: 'test-tenant',
    email: 'test@example.com',
    roles: [],
    scopes,
  };
}

describe('CASL rules reflect scopes', () => {
  it('ability.can returns true for every valid mapped scope', () => {
    const actionArb = fc.stringMatching(/^[a-z][a-z_]{0,19}$/);
    const scopeArb = fc
      .tuple(fc.constantFrom(...knownResources), actionArb)
      .map(([r, a]) => `${r}:${a}`);

    fc.assert(
      fc.property(fc.array(scopeArb, { minLength: 1, maxLength: 10 }), (scopes) => {
        const user = makeUser(scopes);
        const builder = new AbilityBuilder<AppAbility>(createMongoAbility);
        definePermissionSetRules(builder, user);
        const ability = builder.build();

        for (const scope of scopes) {
          const mapped = mapBackendPermission(scope);
          if (mapped) {
            expect(ability.can(mapped.action as Action, mapped.subject)).toBe(true);
          }
        }
      }),
      { numRuns: 100 }
    );
  });
});

/**
 * Platform carve-out in the grant translator. The
 * translator IS the mirror of the backend `permission_granted` matcher.
 */
describe('Platform carve-out in definePermissionSetRules', () => {
  it('`*:*` grants tenant-plane manage but NOT the platform plane', () => {
    const ability = abilityFromScopes(['*:*']);
    // Tenant plane granted.
    expect(ability.can(Actions.MANAGE, Subjects.ASSET)).toBe(true);
    expect(ability.can(Actions.MANAGE, Subjects.TENANT)).toBe(true);
    expect(ability.can(Actions.MANAGE, Subjects.ALL)).toBe(true);
    // Platform plane subtracted (a bare `*` never satisfies platform).
    expect(ability.can(Actions.MANAGE, Subjects.PLATFORM)).toBe(false);
    expect(ability.can(Actions.READ, Subjects.PLATFORM)).toBe(false);
    expect(ability.can(Actions.MANAGE, Subjects.PLATFORM_TENANT)).toBe(false);
    expect(ability.can(Actions.MANAGE, Subjects.PLATFORM_MEMBER)).toBe(false);
  });

  it('`*:read` grants read on the tenant plane but NOT any platform read', () => {
    const ability = abilityFromScopes(['*:read']);
    expect(ability.can(Actions.READ, Subjects.ASSET)).toBe(true);
    expect(ability.can(Actions.READ, Subjects.PLATFORM)).toBe(false);
    expect(ability.can(Actions.READ, Subjects.PLATFORM_TENANT)).toBe(false);
  });

  it('explicit `platform.*:*` grants the whole platform plane (a real platform admin)', () => {
    const ability = abilityFromScopes(['platform.*:*']);
    expect(ability.can(Actions.MANAGE, Subjects.PLATFORM)).toBe(true);
    expect(ability.can(Actions.MANAGE, Subjects.PLATFORM_TENANT)).toBe(true);
    expect(ability.can(Actions.MANAGE, Subjects.PLATFORM_MEMBER)).toBe(true);
  });

  it('`*:*` + `platform.*:*` sees BOTH planes (re-grant overrides the carve-out)', () => {
    const ability = abilityFromScopes(['*:*', 'platform.*:*']);
    expect(ability.can(Actions.MANAGE, Subjects.ASSET)).toBe(true);
    expect(ability.can(Actions.MANAGE, Subjects.PLATFORM)).toBe(true);
    expect(ability.can(Actions.MANAGE, Subjects.PLATFORM_TENANT)).toBe(true);
  });

  it('`platform.tenants:read` grants only that platform sub-resource read', () => {
    const ability = abilityFromScopes(['platform.tenants:read']);
    expect(ability.can(Actions.READ, Subjects.PLATFORM_TENANT)).toBe(true);
    // Not manage on the same subject, nor a sibling platform subject.
    expect(ability.can(Actions.MANAGE, Subjects.PLATFORM_TENANT)).toBe(false);
    expect(ability.can(Actions.READ, Subjects.PLATFORM_MEMBER)).toBe(false);
    // Not the tenant RESOURCE subject (collision guard).
    expect(ability.can(Actions.READ, Subjects.TENANT)).toBe(false);
  });

  it('`tenants:*` grants the tenant RESOURCE but NOT the platform plane', () => {
    const ability = abilityFromScopes(['tenants:*']);
    expect(ability.can(Actions.MANAGE, Subjects.TENANT)).toBe(true);
    expect(ability.can(Actions.MANAGE, Subjects.PLATFORM_TENANT)).toBe(false);
    expect(ability.can(Actions.MANAGE, Subjects.PLATFORM)).toBe(false);
  });

  // The three cases below exercise carve-out branches the Implementation Plan
  // depends on but that were not asserted through the real ability:
  //   (a) platform-plane SIBLING isolation — the exact over-grant the distinct
  //       subjects were introduced to prevent (Impl. Plan step 2);
  //   (b) the NON-platform hierarchy-wildcard expansion in `subjectsForResource`
  //       (only `platform.*` expansion was covered before);
  //   (c) a PARTIAL platform re-grant (`*:*` + a single `platform.<domain>`),
  //       proving phase-3 re-grants exactly one plane subject and the phase-2
  //       carve-out still holds for its siblings.

  it('`platform.console:read` grants ONLY Platform — not sibling PlatformTenant/PlatformMember (sibling isolation)', () => {
    const ability = abilityFromScopes(['platform.console:read']);
    // The granted platform console read.
    expect(ability.can(Actions.READ, Subjects.PLATFORM)).toBe(true);
    // Must NOT bleed into sibling platform subjects — this is precisely why
    // `platform.tenants`/`platform.members` are distinct subjects (not `Platform`).
    expect(ability.can(Actions.READ, Subjects.PLATFORM_TENANT)).toBe(false);
    expect(ability.can(Actions.READ, Subjects.PLATFORM_MEMBER)).toBe(false);
    // Nor the tenant RESOURCE subject.
    expect(ability.can(Actions.READ, Subjects.TENANT)).toBe(false);
  });

  it('a non-platform hierarchy wildcard (`teams.*:read`) expands to Team + every teams.* sub-resource', () => {
    const ability = abilityFromScopes(['teams.*:read']);
    // `teams.*` matches the prefix resource and every `teams.`-prefixed resource
    // (backend matches_resource rule 3), so all corresponding subjects get read.
    expect(ability.can(Actions.READ, Subjects.TEAM)).toBe(true);
    expect(ability.can(Actions.READ, Subjects.TEAM_MEMBER)).toBe(true);
    expect(ability.can(Actions.READ, Subjects.TEAM_INVITATION)).toBe(true);
    expect(ability.can(Actions.READ, Subjects.TEAM_RESOURCE)).toBe(true);
    expect(ability.can(Actions.READ, Subjects.TEAM_QUOTA)).toBe(true);
    // Scoped to the granted action and prefix — no manage, no unrelated subject.
    expect(ability.can(Actions.MANAGE, Subjects.TEAM)).toBe(false);
    expect(ability.can(Actions.READ, Subjects.ASSET)).toBe(false);
    // A non-platform wildcard never touches the platform plane.
    expect(ability.can(Actions.READ, Subjects.PLATFORM)).toBe(false);
  });

  it('`*:*` + a single `platform.tenants:read` re-grants ONLY that sub-resource; sibling platform subjects stay carved out', () => {
    const ability = abilityFromScopes(['*:*', 'platform.tenants:read']);
    // Tenant plane still fully managed by the `*:*` grant.
    expect(ability.can(Actions.MANAGE, Subjects.ASSET)).toBe(true);
    expect(ability.can(Actions.MANAGE, Subjects.TENANT)).toBe(true);
    // The explicit platform re-grant wins over the phase-2 carve-out — but for
    // that sub-resource and action ONLY.
    expect(ability.can(Actions.READ, Subjects.PLATFORM_TENANT)).toBe(true);
    // Everything else on the platform plane remains carved out by phase 2:
    expect(ability.can(Actions.MANAGE, Subjects.PLATFORM_TENANT)).toBe(false);
    expect(ability.can(Actions.MANAGE, Subjects.PLATFORM)).toBe(false);
    expect(ability.can(Actions.READ, Subjects.PLATFORM)).toBe(false);
    expect(ability.can(Actions.READ, Subjects.PLATFORM_MEMBER)).toBe(false);
    expect(ability.can(Actions.MANAGE, Subjects.PLATFORM_MEMBER)).toBe(false);
  });
});
