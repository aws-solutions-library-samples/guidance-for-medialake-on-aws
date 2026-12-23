/**
 * The size of one member's token claim once a Space is given to them: the member's own sets,
 * their Teams' sets, the assumed role baseline, and the Space's entry grant, measured with the
 * server's rule.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';

const { get } = vi.hoisted(() => ({ get: vi.fn() }));

vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, get } };
});

import {
  ASSUMED_ROLE_SET_ID,
  fetchMemberRoles,
  memberScopes,
  roleScopes,
} from '../spaces/memberSize';
import type { PermissionSet } from '../types';

function set(id: string, granted: string[]): PermissionSet {
  return {
    permissionSetId: id,
    tenantId: 't',
    name: id,
    description: '',
    permissions: Object.fromEntries(granted.map((g) => [g, true])),
    status: 'active',
    version: 1,
    createdBy: 'u',
    updatedBy: 'u',
    createdAt: '1',
    updatedAt: '1',
  };
}

beforeEach(() => {
  get.mockReset();
});

describe('memberScopes', () => {
  const sets = new Map([
    [ASSUMED_ROLE_SET_ID, set(ASSUMED_ROLE_SET_ID, ['assets:read'])],
    ['direct', set('direct', ['teams:read'])],
    ['viaTeam', set('viaTeam', ['users:read'])],
    ['other', set('other', ['prompts:read'])],
    ['off', { ...set('off', []), permissions: { 'webhooks:read': false } }],
  ]);

  it('joins the role baseline, direct sets, Team sets and the new entry grant', async () => {
    get.mockImplementation(async (path: string) => {
      if (path.startsWith('teams?')) return { data: { items: [{ teamId: 'tm' }] } };
      if (path === 'permissions/teams/tm/sets') return { data: { permissionSetIds: ['viaTeam'] } };
      throw new Error(path);
    });
    const scopes = await memberScopes('u1', {
      sets,
      directSetIds: ['direct'],
      spaceId: 'agents',
    });
    expect(scopes.sort()).toEqual(
      ['assets:read', 'teams:read', 'users:read', 'spaces.agents:open'].sort()
    );
  });

  it('does not count a permission that is switched off in a set', async () => {
    get.mockResolvedValue({ data: { items: [] } });
    const scopes = await memberScopes('u1', { sets, directSetIds: ['off'], spaceId: 'agents' });
    expect(scopes).not.toContain('webhooks:read');
  });

  it('leaves out sets the member does not hold', async () => {
    get.mockImplementation(async (path: string) =>
      path.startsWith('teams?') ? { data: { items: [] } } : Promise.reject(new Error(path))
    );
    const scopes = await memberScopes('u1', { sets, directSetIds: [], spaceId: 'agents' });
    expect(scopes).not.toContain('prompts:read');
    expect(scopes).not.toContain('teams:read');
  });
});

describe("roleScopes: a member's real role picks the baseline", () => {
  const sets = new Map([
    ['system-viewer', set('system-viewer', ['assets:read'])],
    ['system-editor', set('system-editor', ['assets:read', 'assets:update'])],
  ]);
  it('viewer and editor take their own system set', () => {
    expect(roleScopes('viewer', sets)).toEqual(['assets:read']);
    expect(roleScopes('editor', sets).sort()).toEqual(['assets:read', 'assets:update']);
  });
  it('admin is the tenant wildcard', () => {
    expect(roleScopes('admin', sets)).toEqual(['*:*']);
  });
  it('none is nothing', () => {
    expect(roleScopes('none', sets)).toEqual([]);
  });
  it('an unknown or missing role is assumed to be an editor', () => {
    expect(roleScopes(undefined, sets).sort()).toEqual(['assets:read', 'assets:update']);
    expect(roleScopes('owner-of-all', sets).sort()).toEqual(['assets:read', 'assets:update']);
  });
});

describe('memberScopes with a role', () => {
  const sets = new Map([
    ['system-viewer', set('system-viewer', ['assets:read'])],
    ['system-editor', set('system-editor', ['assets:update'])],
  ]);
  beforeEach(() => {
    get.mockResolvedValue({ data: { items: [] } });
  });
  it('uses the role set and not the Editor set for a viewer', async () => {
    const scopes = await memberScopes('u1', {
      sets,
      directSetIds: [],
      spaceId: 'agents',
      role: 'viewer',
    });
    expect(scopes.sort()).toEqual(['assets:read', 'spaces.agents:open']);
  });
  it('role none holds only the entry grant', async () => {
    const scopes = await memberScopes('u1', {
      sets,
      directSetIds: [],
      spaceId: 'agents',
      role: 'none',
    });
    expect(scopes).toEqual(['spaces.agents:open']);
  });
});

describe('fetchMemberRoles', () => {
  it('reads every page of the tenant members into userId -> role', async () => {
    get
      .mockResolvedValueOnce({
        data: {
          items: [{ userId: 'a', role: 'viewer' }],
          pagination: { hasMore: true, nextCursor: 'c1' },
        },
      })
      .mockResolvedValueOnce({
        data: {
          items: [{ userId: 'b', role: 'admin' }],
          pagination: { hasMore: false, nextCursor: null },
        },
      });
    const roles = await fetchMemberRoles('t 1');
    expect([...roles]).toEqual([
      ['a', 'viewer'],
      ['b', 'admin'],
    ]);
    expect(get.mock.calls[0][0]).toContain('tenants/t%201/members?');
    expect(get.mock.calls[1][0]).toContain('cursor=c1');
  });
  it('rejects when the read is refused, so the screen can say so', async () => {
    get.mockRejectedValue(new Error('403'));
    await expect(fetchMemberRoles('t1')).rejects.toThrow('403');
  });
});
