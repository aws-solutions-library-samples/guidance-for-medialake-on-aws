/**
 * The `entity-views` subject on the client.
 *
 * Two things are being pinned, and the second is the one that bites:
 *
 * 1. the backend→CASL bridge maps `entity-views`, so a real grant lights something
 *    up. `mapBackendPermission` returns `null` for an unmapped resource and the
 *    scope is then **silently dropped** — the exact failure `pipelines.costs`
 *    documents in that table. Without the mapping the whole view builder would be
 *    invisible to every non-wildcard role, with no error anywhere;
 * 2. the mirror does not OVER-grant. `Entity` and `EntityView` are separate
 *    subjects on purpose: a Viewer reads entities and must never reach authoring.
 */

import { describe, expect, it } from 'vitest';
import { renderHook } from '@testing-library/react';
import type { ReactNode } from 'react';
import { AbilityContext, createAbilityFor } from '../ability';
import { Subjects, SubjectTranslationKeys } from '../constants';
import { useEntityViewPermissions } from '../hooks/useEntityViewPermissions';
import { RESOURCE_TO_SUBJECT, mapBackendPermission } from '../utils/permissionMapping';
import { createUser } from './fixtures';

// `createUser` rather than a hand-rolled object: the user shape carries `scopes`
// (not `permissions`) and `userId` (not `id`), and getting either wrong builds an
// EMPTY ability — which makes every "cannot" row pass for the wrong reason. The
// positive rows below are what caught exactly that.
function wrapperFor(scopes: string[]) {
  const ability = createAbilityFor(createUser({ scopes }));
  return ({ children }: { children: ReactNode }) => (
    <AbilityContext.Provider value={ability}>{children}</AbilityContext.Provider>
  );
}

function permissionsFor(scopes: string[]) {
  return renderHook(() => useEntityViewPermissions(), { wrapper: wrapperFor(scopes) }).result
    .current;
}

describe('the backend → CASL bridge', () => {
  it('maps the entity-views resource, so a grant is not silently dropped', () => {
    expect(RESOURCE_TO_SUBJECT['entity-views']).toBe('EntityView');
    expect(mapBackendPermission('entity-views:publish')).toEqual({
      action: 'publish',
      subject: 'EntityView',
    });
  });

  it('keeps EntityView distinct from Entity', () => {
    // Collapsing them would let a Viewer's `entities:read` light up authoring.
    expect(RESOURCE_TO_SUBJECT['entities']).toBe('Entity');
    expect(RESOURCE_TO_SUBJECT['entity-views']).not.toBe(RESOURCE_TO_SUBJECT['entities']);
  });

  it('gives the subject a translation key, like every other subject', () => {
    expect(SubjectTranslationKeys[Subjects.ENTITY_VIEW]).toBe('SUBJECTS.ENTITY_VIEW');
  });
});

describe('the default role shapes, mirrored', () => {
  it('an admin wildcard holds all four actions', () => {
    const p = permissionsFor(['*:*']);
    expect(p).toMatchObject({
      canCreate: true,
      canUpdate: true,
      canPublish: true,
      canDelete: true,
      canAuthor: true,
    });
  });

  it('the power-user shape authors but cannot ship', () => {
    // The seeded Editor set: create/read/list/update/delete, publish withheld.
    const p = permissionsFor([
      'entity-views:create',
      'entity-views:read',
      'entity-views:list',
      'entity-views:update',
      'entity-views:delete',
    ]);
    expect(p.canCreate).toBe(true);
    expect(p.canUpdate).toBe(true);
    expect(p.canDelete).toBe(true);
    expect(p.canAuthor).toBe(true);
    // The one that matters: no publish affordance may be offered.
    expect(p.canPublish).toBe(false);
  });

  it('an entity reader gets no authoring affordance at all', () => {
    // The seeded Viewer set's entity scopes. Rule: a principal with no Entity View
    // permissions has no route to any authoring surface.
    const p = permissionsFor(['entities:read', 'entities:list']);
    expect(p).toMatchObject({
      canCreate: false,
      canRead: false,
      canUpdate: false,
      canPublish: false,
      canDelete: false,
      canAuthor: false,
    });
  });

  it('does not let an Entity grant leak into EntityView', () => {
    // The over-grant direction, asserted directly rather than inferred: a full
    // wildcard on the ENTITY subject must not open the builder.
    const p = permissionsFor(['entities:create', 'entities:update', 'entities:delete']);
    expect(p.canAuthor).toBe(false);
  });
});

describe('canAuthor is the route gate', () => {
  it('opens on ANY of the four, not on create alone', () => {
    // An author who may only update an existing view would otherwise be locked
    // out of the surface that edits it.
    expect(permissionsFor(['entity-views:update']).canAuthor).toBe(true);
    expect(permissionsFor(['entity-views:publish']).canAuthor).toBe(true);
    expect(permissionsFor(['entity-views:delete']).canAuthor).toBe(true);
    expect(permissionsFor(['entity-views:create']).canAuthor).toBe(true);
  });

  it('stays closed for a read-only grant, matching the server', () => {
    // The edge advertises `entity-views:read`, but the handler's any-of accepts
    // only the four management actions — so a read-only grant is not an authoring
    // principal on the server either, and the mirror must not pretend otherwise.
    expect(permissionsFor(['entity-views:read', 'entity-views:list']).canAuthor).toBe(false);
  });

  it('opens for a subject wildcard', () => {
    expect(permissionsFor(['entity-views:*']).canAuthor).toBe(true);
    expect(permissionsFor(['entity-views:*']).canPublish).toBe(true);
  });

  it('is closed for a principal with no scopes at all', () => {
    expect(permissionsFor([]).canAuthor).toBe(false);
  });
});
