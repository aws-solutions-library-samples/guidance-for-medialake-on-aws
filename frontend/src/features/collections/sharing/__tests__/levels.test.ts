import { describe, expect, it } from 'vitest';
import { MAX_GRANTS, grantErrorKey, grantableLevels, tenantWideLevels } from '../levels';

describe('grantableLevels', () => {
  it('stops at the caller own level and never goes above admin', () => {
    expect(grantableLevels('owner')).toEqual(['viewer', 'contributor', 'editor', 'admin']);
    expect(grantableLevels('admin')).toEqual(['viewer', 'contributor', 'editor', 'admin']);
    expect(grantableLevels('contributor')).toEqual(['viewer', 'contributor']);
    expect(grantableLevels(undefined)).toEqual([]);
  });

  it('caps a tenant-wide grant at editor', () => {
    expect(tenantWideLevels('owner')).toEqual(['viewer', 'contributor', 'editor']);
    expect(tenantWideLevels('contributor')).toEqual(['viewer', 'contributor']);
  });
});

describe('grantErrorKey', () => {
  it.each([
    ['GRANT_LIMIT_EXCEEDED', 400, 'SHARING.ERROR.LIMIT'],
    ['TENANT_WIDE_DISABLED', 400, 'SHARING.ERROR.TENANT_DISABLED'],
    ['TENANT_WIDE_LEVEL_TOO_HIGH', 400, 'SHARING.ERROR.TENANT_LEVEL'],
    ['NOT_TEAM_MEMBER', 403, 'SHARING.ERROR.NOT_TEAM_MEMBER'],
    ['VERSION_CONFLICT', 409, 'SHARING.ERROR.CONFLICT'],
    ['OWNER_TRANSFER_NOT_ALLOWED', 400, 'SHARING.ERROR.TRANSFER_NOT_ALLOWED'],
    ['FORBIDDEN', 403, 'SHARING.ERROR.FORBIDDEN'],
    ['SOMETHING', 500, 'SHARING.ERROR.GENERIC'],
  ])('%s (%s) maps to %s', (code, status, key) => {
    expect(grantErrorKey({ code, status })).toBe(key);
  });

  it('keeps the limit in step with the backend', () => {
    expect(MAX_GRANTS).toBe(100);
  });
});
