/**
 * `ensureSpaceSet`: find or create the set that grants only `spaces.<id>:open`, once.
 *
 * Races: two clicks in one browser share one request; two administrators who both find none
 * and both create settle on the same set, and the later one archives its own.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';

const { get, post, del } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), del: vi.fn() }));

vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, get, post, delete: del } };
});

import {
  SpaceSetArchivedError,
  SpaceSetDuplicateError,
  ensureSpaceSet,
  fetchActiveSets,
  prepareAssign,
} from '../spaces/api';
import type { PermissionSet } from '../types';

function set(id: string, createdAt: string, permissions: Record<string, boolean>): PermissionSet {
  return {
    permissionSetId: id,
    tenantId: 't',
    name: 'n',
    description: '',
    permissions,
    status: 'active',
    version: 1,
    createdBy: 'u',
    updatedBy: 'u',
    createdAt,
    updatedAt: createdAt,
  };
}
const AGENTS = { 'spaces.agents:open': true };
const page = (items: PermissionSet[], next: string | null = null) => ({
  data: { items, pagination: { hasMore: next !== null, nextCursor: next } },
});

beforeEach(() => {
  get.mockReset();
  post.mockReset();
  del.mockReset();
});

describe('fetchActiveSets', () => {
  it('follows the cursor, because a page can come back short', async () => {
    get
      .mockResolvedValueOnce(page([set('a', '1', {})], 'c1'))
      .mockResolvedValueOnce(page([set('b', '2', {})]));
    const sets = await fetchActiveSets();
    expect(sets.map((s) => s.permissionSetId)).toEqual(['a', 'b']);
    expect(get.mock.calls[1][0]).toContain('cursor=c1');
  });
});

describe('ensureSpaceSet', () => {
  it('reuses the set that exists and creates nothing', async () => {
    get.mockResolvedValue(page([set('s1', '2026-01-01', AGENTS)]));
    const result = await ensureSpaceSet('agents');
    expect(result.permissionSetId).toBe('s1');
    expect(post).not.toHaveBeenCalled();
  });

  it('creates it once, named for the Space, granting only the entry permission', async () => {
    const created = set('new', '2026-02-01', AGENTS);
    get.mockResolvedValueOnce(page([])).mockResolvedValueOnce(page([created]));
    post.mockResolvedValue({ data: created });
    const result = await ensureSpaceSet('agents');
    expect(result.permissionSetId).toBe('new');
    expect(post).toHaveBeenCalledTimes(1);
    expect(post.mock.calls[0][0]).toBe('permissions');
    expect(post.mock.calls[0][1]).toMatchObject({
      name: 'Space access: agents',
      permissions: { 'spaces.agents:open': true },
    });
    expect(Object.keys(post.mock.calls[0][1].permissions)).toEqual(['spaces.agents:open']);
    expect(del).not.toHaveBeenCalled();
  });

  it('shares one request between two calls in the same browser', async () => {
    const created = set('new', '2026-02-01', AGENTS);
    get.mockResolvedValueOnce(page([])).mockResolvedValueOnce(page([created]));
    post.mockResolvedValue({ data: created });
    const [a, b] = await Promise.all([ensureSpaceSet('agents'), ensureSpaceSet('agents')]);
    expect(a).toBe(b);
    expect(post).toHaveBeenCalledTimes(1);
  });

  it('does not share between different Spaces', async () => {
    get.mockResolvedValue(
      page([set('x', '1', AGENTS), set('y', '1', { 'spaces.library:open': true })])
    );
    const [a, b] = await Promise.all([ensureSpaceSet('agents'), ensureSpaceSet('library')]);
    expect([a.permissionSetId, b.permissionSetId]).toEqual(['x', 'y']);
    expect(post).not.toHaveBeenCalled();
  });

  it('archives its own set and uses the earlier one when another administrator won the race', async () => {
    const mine = set('mine', '2026-02-01T00:00:02Z', AGENTS);
    const theirs = set('theirs', '2026-02-01T00:00:01Z', AGENTS);
    get.mockResolvedValueOnce(page([])).mockResolvedValueOnce(page([mine, theirs]));
    post.mockResolvedValue({ data: mine });
    del.mockResolvedValue(undefined);
    const result = await ensureSpaceSet('agents');
    expect(result.permissionSetId).toBe('theirs');
    expect(del).toHaveBeenCalledWith('permissions/mine');
  });

  it('keeps its own set when it is the earlier one (the other administrator archives theirs)', async () => {
    const mine = set('mine', '2026-02-01T00:00:01Z', AGENTS);
    const theirs = set('theirs', '2026-02-01T00:00:02Z', AGENTS);
    get.mockResolvedValueOnce(page([])).mockResolvedValueOnce(page([theirs, mine]));
    post.mockResolvedValue({ data: mine });
    const result = await ensureSpaceSet('agents');
    expect(result.permissionSetId).toBe('mine');
    expect(del).not.toHaveBeenCalled();
  });

  it('uses the set that appeared when the create is refused', async () => {
    const theirs = set('theirs', '1', AGENTS);
    get.mockResolvedValueOnce(page([])).mockResolvedValueOnce(page([theirs]));
    post.mockRejectedValue(new Error('name exists'));
    expect((await ensureSpaceSet('agents')).permissionSetId).toBe('theirs');
  });

  it('fails when the create is refused and no usable set exists (the name holds a wider set)', async () => {
    const wider = set('wide', '1', { 'spaces.agents:open': true, 'assets:read': true });
    get.mockResolvedValue(page([wider]));
    post.mockRejectedValue(new Error('name exists'));
    await expect(ensureSpaceSet('agents')).rejects.toThrow('name exists');
  });

  it('refuses an id that is not a Space id before any request', async () => {
    await expect(ensureSpaceSet('agents.x')).rejects.toThrow();
    await expect(ensureSpaceSet('../x')).rejects.toThrow();
    expect(get).not.toHaveBeenCalled();
    expect(post).not.toHaveBeenCalled();
  });

  it('lets a later call try again after a failure', async () => {
    get.mockRejectedValueOnce(new Error('down'));
    await expect(ensureSpaceSet('agents')).rejects.toThrow('down');
    get.mockResolvedValue(page([set('s1', '1', AGENTS)]));
    expect((await ensureSpaceSet('agents')).permissionSetId).toBe('s1');
  });
});

describe('ensureSpaceSet: the loser cannot be archived', () => {
  it('throws an error that carries the winner and the spare set', async () => {
    const mine = set('mine', '2026-02-01T00:00:02Z', AGENTS);
    const theirs = set('theirs', '2026-02-01T00:00:01Z', AGENTS);
    get.mockResolvedValueOnce(page([])).mockResolvedValueOnce(page([mine, theirs]));
    post.mockResolvedValue({ data: mine });
    del.mockRejectedValue(new Error('403'));
    const error = await ensureSpaceSet('agents').catch((e) => e);
    expect(error).toBeInstanceOf(SpaceSetDuplicateError);
    expect(error.winner.permissionSetId).toBe('theirs');
    expect(error.spare.permissionSetId).toBe('mine');
  });
});

describe('prepareAssign: the set to assign to, read just before the assignment', () => {
  const detail = (ps: PermissionSet) => ({ data: ps });

  it('creates the set on the first assign, settles the winner, and returns it', async () => {
    const created = set('new', '2026-02-01', AGENTS);
    let lists = 0;
    get.mockImplementation(async (path: string) => {
      if (path === 'permissions/new') return detail(created);
      lists += 1;
      return page(lists === 1 ? [] : [created]);
    });
    post.mockResolvedValue({ data: created });
    const result = await prepareAssign('agents');
    expect(result.set.permissionSetId).toBe('new');
    expect(result.spare).toBeNull();
    expect(post).toHaveBeenCalledTimes(1);
  });

  it('reuses the set that exists without a write', async () => {
    const existing = set('s1', '1', AGENTS);
    get.mockImplementation(async (path: string) =>
      path === 'permissions/s1' ? detail(existing) : page([existing])
    );
    const result = await prepareAssign('agents');
    expect(result.set.permissionSetId).toBe('s1');
    expect(post).not.toHaveBeenCalled();
  });

  it('picks the live set when the one it found was archived in between', async () => {
    const old = set('old', '1', AGENTS);
    const live = set('live', '2', AGENTS);
    let lists = 0;
    get.mockImplementation(async (path: string) => {
      if (path === 'permissions/old') return detail({ ...old, status: 'archived' });
      lists += 1;
      return page(lists === 1 ? [old] : [live]);
    });
    const result = await prepareAssign('agents');
    expect(result.set.permissionSetId).toBe('live');
  });

  it('stops with an error when the set was archived and no live one exists', async () => {
    const old = set('old', '1', AGENTS);
    let lists = 0;
    get.mockImplementation(async (path: string) => {
      if (path === 'permissions/old') return detail({ ...old, status: 'archived' });
      lists += 1;
      return page(lists === 1 ? [old] : []);
    });
    await expect(prepareAssign('agents')).rejects.toBeInstanceOf(SpaceSetArchivedError);
    expect(post).not.toHaveBeenCalled();
  });

  it('goes on with the winner and reports the spare when the loser cannot be archived', async () => {
    const mine = set('mine', '2026-02-01T00:00:02Z', AGENTS);
    const theirs = set('theirs', '2026-02-01T00:00:01Z', AGENTS);
    let lists = 0;
    get.mockImplementation(async (path: string) => {
      if (path === 'permissions/theirs') return detail(theirs);
      lists += 1;
      return page(lists === 1 ? [] : [mine, theirs]);
    });
    post.mockResolvedValue({ data: mine });
    del.mockRejectedValue(new Error('403'));
    const result = await prepareAssign('agents');
    expect(result.set.permissionSetId).toBe('theirs');
    expect(result.spare?.permissionSetId).toBe('mine');
  });
});
