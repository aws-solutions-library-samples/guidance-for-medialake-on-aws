/**
 * User Query Keys — Unit Tests
 *
 * Validates the query key factory produces correct hierarchical keys.
 */

import { describe, it, expect } from 'vitest';
import { userAdminKeys } from '../api/userKeys';

describe('userAdminKeys', () => {
  it('produces root key', () => {
    expect(userAdminKeys.all).toEqual(['users-admin']);
  });

  it('produces lists key', () => {
    expect(userAdminKeys.lists()).toEqual(['users-admin', 'list']);
  });

  it('produces filtered list key', () => {
    const filters = { limit: 10 };
    expect(userAdminKeys.list(filters)).toEqual(['users-admin', 'list', { limit: 10 }]);
  });

  it('produces detail key', () => {
    expect(userAdminKeys.detail('usr-123')).toEqual(['users-admin', 'detail', 'usr-123']);
  });

  it('produces custom key', () => {
    expect(userAdminKeys.custom('available-tenants')).toEqual(['users-admin', 'available-tenants']);
  });

  it('list key is a prefix of filtered list key', () => {
    const listKey = userAdminKeys.lists();
    const filteredKey = userAdminKeys.list({ limit: 20 });
    expect(filteredKey.slice(0, listKey.length)).toEqual(listKey);
  });
});
