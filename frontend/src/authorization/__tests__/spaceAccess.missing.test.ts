import { describe, expect, it } from 'vitest';
import { intersectScopes, missingScopes } from '../utils/spaceAccess';

describe('missingScopes', () => {
  it('lists the Space scopes the claims do not grant, in the Space order', () => {
    expect(missingScopes(['agents:read'], ['assets:read', 'agents:read', 'search:read'])).toEqual([
      'assets:read',
      'search:read',
    ]);
  });
  it('lists none when the claims grant all of them', () => {
    expect(missingScopes(['*:*'], ['assets:read', 'agents:invoke'])).toEqual([]);
  });
  it('lists every scope for empty or absent claims', () => {
    expect(missingScopes(undefined, ['assets:read'])).toEqual(['assets:read']);
    expect(missingScopes([], ['assets:read'])).toEqual(['assets:read']);
  });
  it('a resource wildcard in the claims grants the scope under it', () => {
    expect(missingScopes(['assets.*:read'], ['assets.images:read'])).toEqual([]);
  });
  it('the platform carve-out holds: a bare wildcard does not grant a platform scope', () => {
    expect(missingScopes(['*:*'], ['platform.users:read'])).toEqual(['platform.users:read']);
  });
});

describe('the wildcard limit: a user who holds part of a wildcard Space scope is listed as missing it', () => {
  // The ability still keeps what the user holds (intersectScopes is non-empty), so the only
  // effect is a notice. Pinned so the limit is written down; see the shortcut note on missingScopes.
  it.each([
    ['assets.images:read', 'assets.*:read'],
    ['assets:read', 'assets.*:read'],
    ['agents:invoke', 'agents:*'],
    ['agents:read', 'agents:*'],
  ])('claims %s, Space scope %s: listed as missing, ability keeps a part', (claim, scope) => {
    expect(missingScopes([claim], [scope])).toEqual([scope]);
    expect(intersectScopes([claim], [scope]).length).toBeGreaterThan(0);
  });

  it('holding two actions of a wildcard action scope is still listed as missing', () => {
    expect(missingScopes(['agents:invoke', 'agents:read'], ['agents:*'])).toEqual(['agents:*']);
  });

  it('the exact wildcard grants it', () => {
    expect(missingScopes(['agents:*'], ['agents:*'])).toEqual([]);
    expect(missingScopes(['*:*'], ['agents:*', 'assets.*:read'])).toEqual([]);
  });

  it('a user who holds nothing under the scope is missing it and keeps nothing', () => {
    expect(missingScopes(['assets.images:read'], ['assets:read'])).toEqual(['assets:read']);
    expect(intersectScopes(['assets.images:read'], ['assets:read'])).toEqual([]);
  });
});
