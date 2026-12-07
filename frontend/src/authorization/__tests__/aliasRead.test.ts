/**
 * The AI Models Aliases tab shows only to a user who can list aliases: an Editor holds
 * `models:read` alone, and `/models/aliases` answers it 403.
 */

import { describe, expect, it } from 'vitest';
import { createAbilityFor } from '../ability';
import { createUser } from './fixtures';

const can = (scopes: string[], action: string, subject: string) =>
  createAbilityFor(createUser({ scopes })).can(action as never, subject as never);

describe('Alias and Model read', () => {
  it('a tenant admin and models.aliases:list may list aliases', () => {
    expect(can(['*:*'], 'list', 'Alias')).toBe(true);
    expect(can(['models.aliases:list'], 'list', 'Alias')).toBe(true);
  });

  it('models:read alone reads models but not aliases', () => {
    expect(can(['models:read'], 'read', 'Model')).toBe(true);
    expect(can(['models:read'], 'list', 'Alias')).toBe(false);
  });
});
