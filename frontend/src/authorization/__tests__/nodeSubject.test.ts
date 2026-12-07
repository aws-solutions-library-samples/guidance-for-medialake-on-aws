/**
 * The `nodes` subject on the client.
 *
 * The backend moved the node catalog and its preset library off `pipelines:*`
 * onto a dedicated `nodes:*` family. Three things are pinned here, and the first
 * is the one that fails silently:
 *
 * 1. the backend→CASL bridge maps `nodes`. `mapBackendPermission` returns `null`
 *    for an unmapped resource and the scope is then **dropped without an error**
 *    — the exact failure `pipelines.costs` documents in that table. Without the
 *    mapping, flipping route enforcement would leave the presets page and the
 *    node catalog invisible to every non-wildcard principal, including the
 *    Editor the backend just granted `nodes:update`;
 * 2. `Node` stays distinct from `Pipeline`, in BOTH directions. This is the whole
 *    reason the family exists — a pipeline grant must not confer preset
 *    authoring, and a node grant must not confer pipeline authority;
 * 3. a tenant wildcard satisfies `Node` (it is a tenant-plane noun) while the
 *    platform carve-out keeps `platform.nodes` out of its reach.
 */

import { describe, expect, it } from 'vitest';
import { createAbilityFor } from '../ability';
import { Subjects, SubjectTranslationKeys } from '../constants';
import {
  RESOURCE_TO_SUBJECT,
  mapBackendPermission,
  subjectsForResource,
} from '../utils/permissionMapping';
import { createUser } from './fixtures';

function abilityFor(scopes: string[]) {
  return createAbilityFor(createUser({ scopes }));
}

describe('the backend → CASL bridge', () => {
  it('maps the nodes resource, so a grant is not silently dropped', () => {
    expect(RESOURCE_TO_SUBJECT['nodes']).toBe('Node');
    expect(mapBackendPermission('nodes:read')).toEqual({ action: 'read', subject: 'Node' });
    expect(mapBackendPermission('nodes:update')).toEqual({ action: 'update', subject: 'Node' });
  });

  it('keeps Node distinct from Pipeline', () => {
    expect(RESOURCE_TO_SUBJECT['pipelines']).toBe('Pipeline');
    expect(RESOURCE_TO_SUBJECT['nodes']).not.toBe(RESOURCE_TO_SUBJECT['pipelines']);
  });

  it('resolves the exact resource to exactly one subject', () => {
    expect(subjectsForResource('nodes')).toEqual(['Node']);
  });

  it('gives the subject a translation key, like every other subject', () => {
    expect(SubjectTranslationKeys[Subjects.NODE]).toBe('SUBJECTS.NODE');
  });

  it('has no separate preset subject — presets ride the node capability', () => {
    // A `nodes.presets` mapping would imply presets are separately grantable.
    // They are not: the backend registry deliberately has no such resource.
    expect(RESOURCE_TO_SUBJECT['nodes.presets']).toBeUndefined();
  });
});

describe('the seeded role shapes, mirrored', () => {
  it('the Viewer grant reads but does not author', () => {
    const ability = abilityFor(['nodes:read', 'pipelines:read', 'pipelines:list']);
    expect(ability.can('read', 'Node')).toBe(true);
    // The presets page gate.
    expect(ability.can('update', 'Node')).toBe(false);
  });

  it('the Editor grant authors presets', () => {
    const ability = abilityFor(['nodes:read', 'nodes:update', 'pipelines:update']);
    expect(ability.can('read', 'Node')).toBe(true);
    expect(ability.can('update', 'Node')).toBe(true);
    // Catalog deletion is not part of the Editor set.
    expect(ability.can('delete', 'Node')).toBe(false);
  });

  it('a tenant wildcard satisfies the whole family', () => {
    const ability = abilityFor(['*:*']);
    expect(ability.can('read', 'Node')).toBe(true);
    expect(ability.can('update', 'Node')).toBe(true);
    expect(ability.can('delete', 'Node')).toBe(true);
  });
});

describe('no cross-family leakage', () => {
  it('a full pipelines grant does not open the node catalog', () => {
    // The over-grant direction, asserted directly: before the dedicated subject existed these
    // routes gated on `pipelines:*`, so a mirror that still collapsed them would
    // offer preset authoring to anyone holding a pipeline grant.
    const ability = abilityFor(['pipelines:read', 'pipelines:update', 'pipelines:delete']);
    expect(ability.can('read', 'Node')).toBe(false);
    expect(ability.can('update', 'Node')).toBe(false);
  });

  it('a nodes grant does not open pipelines', () => {
    const ability = abilityFor(['nodes:read', 'nodes:update']);
    expect(ability.can('read', 'Pipeline')).toBe(false);
    expect(ability.can('update', 'Pipeline')).toBe(false);
  });

  it('a nodes grant never reaches the platform plane', () => {
    // `platform.nodes:manage` is the cross-tenant catalog authority; the tenant
    // noun must not imply it, and neither must a tenant wildcard.
    expect(abilityFor(['nodes:*']).can('manage', 'Platform')).toBe(false);
    expect(abilityFor(['*:*']).can('manage', 'Platform')).toBe(false);
  });
});
