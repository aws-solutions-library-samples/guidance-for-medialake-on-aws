/**
 * `PlatformModel` (self-hosted runtime models): only a platform scope unlocks it, so a tenant
 * admin's `*:*` or `models:*` does not show the Self-hosted and Locations tabs.
 */

import { describe, expect, it } from 'vitest';
import { createAbilityFor } from '../ability';
import { createUser } from './fixtures';

const can = (scopes: string[]) =>
  createAbilityFor(createUser({ scopes })).can('read', 'PlatformModel');

describe('PlatformModel', () => {
  it('is granted by a platform wildcard and by platform.models:read', () => {
    expect(can(['*:*', 'platform.*:*'])).toBe(true);
    expect(can(['platform.models:read'])).toBe(true);
  });

  it('is not granted by a tenant wildcard or by models permissions', () => {
    expect(can(['*:*'])).toBe(false);
    expect(can(['models:*', 'models.aliases:*'])).toBe(false);
    expect(can([])).toBe(false);
  });
});
