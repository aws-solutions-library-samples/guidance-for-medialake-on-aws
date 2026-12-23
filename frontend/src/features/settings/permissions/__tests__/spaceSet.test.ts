/**
 * The permission set that grants only `spaces.<id>:open`: its name, how it is recognised, and
 * which one wins when more than one exists.
 */
import { describe, expect, it } from 'vitest';
import type { PermissionSet } from '../types';
import { isSpaceSet, pickSpaceSet, spaceSetName } from '../spaces/spaceSet';

function ps(over: Partial<PermissionSet>): PermissionSet {
  return {
    permissionSetId: 'a',
    tenantId: 't',
    name: 'x',
    description: '',
    permissions: {},
    status: 'active',
    version: 1,
    createdBy: 'u',
    updatedBy: 'u',
    createdAt: '2026-01-01T00:00:00Z',
    updatedAt: '2026-01-01T00:00:00Z',
    ...over,
  };
}

describe('spaceSetName', () => {
  it('names the set for the Space', () => {
    expect(spaceSetName('agents')).toBe('Space access: agents');
  });
});

describe('isSpaceSet', () => {
  it('accepts an active set that grants exactly the Space entry permission', () => {
    expect(isSpaceSet(ps({ permissions: { 'spaces.agents:open': true } }), 'agents')).toBe(true);
  });
  it('refuses a set that grants more', () => {
    const more = ps({ permissions: { 'spaces.agents:open': true, 'assets:read': true } });
    expect(isSpaceSet(more, 'agents')).toBe(false);
  });
  it('refuses a set for another Space, even with the same name', () => {
    const other = ps({
      name: spaceSetName('agents'),
      permissions: { 'spaces.library:open': true },
    });
    expect(isSpaceSet(other, 'agents')).toBe(false);
  });
  it('refuses an archived set', () => {
    const archived = ps({ status: 'archived', permissions: { 'spaces.agents:open': true } });
    expect(isSpaceSet(archived, 'agents')).toBe(false);
  });
  it('ignores entries that are false, and refuses a set whose only entry is false', () => {
    expect(isSpaceSet(ps({ permissions: { 'spaces.agents:open': false } }), 'agents')).toBe(false);
    const withOff = ps({ permissions: { 'spaces.agents:open': true, 'assets:read': false } });
    expect(isSpaceSet(withOff, 'agents')).toBe(true);
  });
  it('refuses a wildcard that would open every Space', () => {
    expect(isSpaceSet(ps({ permissions: { 'spaces.*:open': true } }), 'agents')).toBe(false);
  });
});

describe('pickSpaceSet', () => {
  const mine = { 'spaces.agents:open': true };
  it('is null when none matches', () => {
    expect(pickSpaceSet([ps({ permissions: { 'assets:read': true } })], 'agents')).toBeNull();
  });
  it('takes the earliest created, then the lowest id, so every browser picks the same one', () => {
    const late = ps({ permissionSetId: 'a', createdAt: '2026-02-01T00:00:00Z', permissions: mine });
    const early2 = ps({
      permissionSetId: 'c',
      createdAt: '2026-01-01T00:00:00Z',
      permissions: mine,
    });
    const early1 = ps({
      permissionSetId: 'b',
      createdAt: '2026-01-01T00:00:00Z',
      permissions: mine,
    });
    expect(pickSpaceSet([late, early2, early1], 'agents')?.permissionSetId).toBe('b');
    expect(pickSpaceSet([early1, early2, late], 'agents')?.permissionSetId).toBe('b');
  });
});
