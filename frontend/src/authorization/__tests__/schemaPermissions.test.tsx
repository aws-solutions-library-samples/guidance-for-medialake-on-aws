/**
 * `useSchemaPermissions` mirrors the schema roles: viewer reads; editor creates, edits,
 * publishes, deprecates and archives; admin also deletes and changes write mode and
 * versioning; only platform authority edits system records.
 */
import { describe, expect, it } from 'vitest';
import { renderHook } from '@testing-library/react';
import type { ReactNode } from 'react';

import { AbilityContext, createAbilityFor } from '../ability';
import { useSchemaPermissions } from '../hooks/useSchemaPermissions';
import { createUser } from './fixtures';

const EDITOR = [
  'schemas:read',
  'schemas:list',
  'schemas:create',
  'schemas:update',
  'schemas:publish',
  'schemas:deprecate',
  'schemas:archive',
];

function permissionsFor(scopes: string[]) {
  const wrapper = ({ children }: { children: ReactNode }) => (
    <AbilityContext.Provider value={createAbilityFor(createUser({ scopes }))}>
      {children}
    </AbilityContext.Provider>
  );
  return renderHook(() => useSchemaPermissions(), { wrapper }).result.current;
}

describe('useSchemaPermissions', () => {
  it('a viewer reads only', () => {
    const p = permissionsFor(['schemas:read']);
    expect(p.canRead).toBe(true);
    expect([p.canCreate, p.canUpdate, p.canPublish, p.canDeprecate, p.canArchive]).toEqual([
      false,
      false,
      false,
      false,
      false,
    ]);
    expect(p.canDelete || p.canAdmin).toBe(false);
  });

  it('an editor authors and retires but neither deletes nor governs', () => {
    const p = permissionsFor(EDITOR);
    expect([p.canCreate, p.canUpdate, p.canPublish, p.canDeprecate, p.canArchive]).toEqual([
      true,
      true,
      true,
      true,
      true,
    ]);
    expect(p.canDelete).toBe(false);
    expect(p.canAdmin).toBe(false);
    expect(p.mayChangeOrigin('system')).toBe(false);
    expect(p.mayChangeOrigin('tenant')).toBe(true);
  });

  it('a tenant admin also deletes and governs, but never edits a system record', () => {
    const p = permissionsFor(['*:*']);
    expect(p.canDelete).toBe(true);
    expect(p.canAdmin).toBe(true);
    expect(p.isPlatformAdmin).toBe(false);
    expect(p.mayChangeOrigin('system')).toBe(false);
  });

  it('platform authority edits system records', () => {
    const p = permissionsFor(['*:*', 'platform.*:*']);
    expect(p.isPlatformAdmin).toBe(true);
    expect(p.mayChangeOrigin('system')).toBe(true);
  });
});
