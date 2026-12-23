/**
 * The Assign screen: which Spaces it lists, who may use it, the one-hour notice, the set made on
 * the first assignment, and the size warning measured from each member's real role.
 *
 * Only the network (`api`), the registry and the two assignment panels' own lists are stubbed.
 * The hooks, the size rule and the system-set scope lists (read from the fixture the server's
 * `normalize_scopes` is held to) are real.
 */
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const { get, post, del, toastMock } = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  del: vi.fn(),
  toastMock: { success: vi.fn(), error: vi.fn(), warning: vi.fn() },
}));

vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, get, post, delete: del } };
});

vi.mock('@/shared/components/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/components/ui/primitives')>();
  return { ...actual, toast: toastMock };
});

vi.mock('@/features/spaces/registry', () => ({
  spaceRegistry: {
    ids: () => ['agents', 'library'],
    manifest: async (id: string) => ({ id, name: id === 'agents' ? 'Agents' : 'Library' }),
  },
}));

vi.mock('@/features/users/api/usersHooks', () => ({
  useAllTenantUsers: () => ({
    data: {
      data: {
        items: [
          { userId: 'u1', email: 'ada@x.io' },
          { userId: 'u2', email: 'bob@x.io' },
          { userId: 'u9', email: 'new@x.io' },
        ],
      },
    },
  }),
}));

// The panels have their own tests. Here they report the candidate and expose `beforeAssign`.
const assigned = vi.hoisted(() => ({ ids: [] as string[], errors: [] as unknown[] }));
type PanelProps = {
  permissionSetId: string;
  onCandidateChange: (v: never) => void;
  beforeAssign: () => Promise<string>;
};
function stub(name: string, candidate: string) {
  return ({ permissionSetId, onCandidateChange, beforeAssign }: PanelProps) => (
    <div data-testid={`${name}-panel`}>
      <span data-testid={`${name}-set`}>{permissionSetId}</span>
      <button onClick={() => onCandidateChange(candidate as never)}>pick-{name}</button>
      <button
        onClick={() =>
          beforeAssign().then(
            (id) => assigned.ids.push(id),
            (e) => assigned.errors.push(e)
          )
        }
      >
        assign-{name}
      </button>
    </div>
  );
}
vi.mock('../TeamAssignmentPanel', () => ({ TeamAssignmentPanel: stub('team', 'big-team') }));
vi.mock('../UserAssignmentPanel', () => ({ UserAssignmentPanel: stub('user', 'u9') }));

import { UserContext } from '@/authorization';
import { claimBytes } from '../../spaces/tokenSize';
import en from '@/i18n/locales/en/common.json';
import fr from '@/i18n/locales/fr/common.json';
import { SpaceAssignScreen } from '../SpaceAssignScreen';

const REPO = join(dirname(fileURLToPath(import.meta.url)), '../../../../../../..');
const FIXTURE = JSON.parse(
  readFileSync(
    join(REPO, 'layers/shared-utilities/tests/fixtures/normalize_scopes_cases.json'),
    'utf8'
  )
) as { name: string; scopes: string[] }[];
const fixture = (name: string) => FIXTURE.find((c) => c.name === name)!.scopes;
const EDITOR = fixture('system editor set');
const VIEWER = fixture('system viewer set');
const ADMIN = fixture('system administrator set');

const ADMIN_SCOPES = [
  'permissions:list',
  'permissions:read',
  'permissions:create',
  'permissions.assignments:add',
  'permissions.assignments:remove',
];

function ps(id: string, granted: string[], createdAt = '1') {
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
    createdAt,
    updatedAt: createdAt,
  };
}
const systemSets = () => [
  ps('system-viewer', VIEWER),
  ps('system-editor', EDITOR),
  ps('tenant-administrators', ADMIN),
];

/** Scopes that make `base` exactly `target` bytes once normalised (no wildcard collapses them). */
function padTo(base: string[], target: number): string[] {
  const out = [...base];
  let guard = 0;
  while (claimBytes(out) < target && guard++ < 500) {
    const left = target - claimBytes(out);
    const name = left > 40 ? `fill${out.length}` : 'f'.repeat(Math.max(1, left - ':read,'.length));
    out.push(`${name}:read`);
  }
  expect(claimBytes(out)).toBe(target);
  return out;
}

let sets: ReturnType<typeof ps>[] = [];
let assignedUsers: string[] = [];
let teamMembers: string[] = [];
let usersBySet: Record<string, string[]> = {};
let roles: Record<string, string> = {};
let rolesRefused = false;
let setsRefused = false;
let memberTeamsRefused: string[] = [];
let statusOf: Record<string, string> = {};

function route(path: string) {
  if (path.startsWith('permissions?')) {
    if (setsRefused) throw new Error('403');
    return { data: { items: sets, pagination: { hasMore: false, nextCursor: null } } };
  }
  const detail = /^permissions\/([^/?]+)$/.exec(path);
  if (detail) {
    const found = sets.find((s) => s.permissionSetId === detail[1]);
    return { data: { ...found, status: statusOf[detail[1]] ?? found?.status } };
  }
  const users = /^permissions\/([^/]+)\/users$/.exec(path);
  if (users)
    return {
      data: { users: users[1] === 'ss-agents' ? assignedUsers : (usersBySet[users[1]] ?? []) },
    };
  if (/^permissions\/[^/]+\/teams$/.test(path)) return { data: { teams: [] } };
  if (path.startsWith('tenants/t1/members?')) {
    if (rolesRefused) throw new Error('403');
    const items = Object.entries(roles).map(([userId, role]) => ({ userId, role }));
    return { data: { items, pagination: { hasMore: false, nextCursor: null } } };
  }
  const memberTeams = /^teams\?memberId=(.+)$/.exec(path);
  if (memberTeams) {
    if (memberTeamsRefused.includes(decodeURIComponent(memberTeams[1]))) throw new Error('403');
    return { data: { items: [] } };
  }
  if (path.startsWith('teams/') && path.endsWith('/members')) {
    if (path.startsWith('teams/broken/')) throw new Error('403');
    return { data: { items: teamMembers.map((userId) => ({ userId })) } };
  }
  throw new Error(`unexpected GET ${path}`);
}

function renderScreen(scopes: string[] = ADMIN_SCOPES) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <UserContext.Provider value={{ scopes, tenantId: 't1' } as never}>
        <SpaceAssignScreen />
      </UserContext.Provider>
    </QueryClientProvider>
  );
}

const agentsSet = () => ps('ss-agents', ['spaces.agents:open'], '5');
const warning = () => screen.findByTestId('space-size-warning');
const noWarningAfterMeasuring = async () => {
  await screen.findByTestId('user-panel');
  await waitFor(() =>
    expect(get.mock.calls.some((c) => String(c[0]).startsWith('teams?memberId='))).toBe(true)
  );
  await new Promise((r) => setTimeout(r, 60));
  expect(screen.queryByTestId('space-size-warning')).toBeNull();
};

beforeEach(() => {
  get.mockReset();
  post.mockReset();
  del.mockReset();
  Object.values(toastMock).forEach((m) => m.mockReset());
  get.mockImplementation(async (path: string) => route(path));
  sets = [...systemSets(), agentsSet()];
  assignedUsers = [];
  teamMembers = [];
  usersBySet = {};
  roles = {};
  rolesRefused = false;
  setsRefused = false;
  memberTeamsRefused = [];
  statusOf = {};
  assigned.ids = [];
  assigned.errors = [];
});

describe('who may use the screen', () => {
  it.each(ADMIN_SCOPES)('is refused without %s, and reads nothing', async (missing) => {
    renderScreen(ADMIN_SCOPES.filter((s) => s !== missing));
    expect(await screen.findByTestId('space-assign-denied')).toBeTruthy();
    expect(screen.queryByTestId('space-assign-delay-notice')).toBeNull();
    expect(get).not.toHaveBeenCalled();
  });

  it('is open to a tenant administrator holding the wildcard', async () => {
    renderScreen(['*:*']);
    expect(await screen.findByTestId('space-assign-delay-notice')).toBeTruthy();
  });

  it('is refused to the platform wildcard, which opens no tenant permission', async () => {
    renderScreen(['platform.*:*']);
    expect(await screen.findByTestId('space-assign-denied')).toBeTruthy();
  });
});

describe('the list, the notice and switching Spaces', () => {
  it('lists only Spaces in the registry, by manifest name', async () => {
    sets = [...systemSets(), ps('ss-ghost', ['spaces.ghost:open'])];
    renderScreen();
    expect(await screen.findByRole('button', { name: 'Agents' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Library' })).toBeTruthy();
    expect(screen.queryByText(/ghost/i)).toBeNull();
  });

  it('shows the one-hour notice', async () => {
    renderScreen();
    expect((await screen.findByTestId('space-assign-delay-notice')).textContent).toMatch(
      /one hour/i
    );
  });

  it('switches to the Space that is clicked, and starts its panel afresh', async () => {
    sets = [...systemSets(), agentsSet(), ps('ss-library', ['spaces.library:open'], '6')];
    roles = { u9: 'editor' };
    renderScreen();
    expect((await screen.findByTestId('user-set')).textContent).toBe('ss-agents');
    await userEvent.click(screen.getByRole('button', { name: 'pick-user' }));
    await warning();

    await userEvent.click(screen.getByRole('button', { name: 'Library' }));
    await waitFor(() => expect(screen.getByTestId('user-set').textContent).toBe('ss-library'));
    expect(screen.getByRole('button', { name: 'Library' }).getAttribute('aria-pressed')).toBe(
      'true'
    );
    // The picked user belonged to the Agents panel; Library's panel starts with no one picked.
    expect(screen.queryByTestId('space-size-warning')).toBeNull();
  });
});

describe('the set is made by the first assignment, not by looking', () => {
  it('writes nothing while the screen is only viewed, and shows no create button', async () => {
    sets = systemSets();
    renderScreen();
    expect((await screen.findByTestId('user-set')).textContent).toBe('');
    expect(screen.queryByRole('button', { name: /create access set/i })).toBeNull();
    expect(post).not.toHaveBeenCalled();
    expect(del).not.toHaveBeenCalled();
  });

  it('creates the set on the first add and hands its id to the assignment', async () => {
    sets = systemSets();
    const created = agentsSet();
    post.mockImplementation(async () => {
      sets = [...sets, created];
      return { data: created };
    });
    renderScreen();
    await userEvent.click(await screen.findByRole('button', { name: 'assign-user' }));
    await waitFor(() => expect(assigned.ids).toEqual(['ss-agents']));
    expect(post).toHaveBeenCalledTimes(1);
    expect(post.mock.calls[0][1].permissions).toEqual({ 'spaces.agents:open': true });
  });

  it('reuses the set that exists: no create', async () => {
    renderScreen();
    expect((await screen.findByTestId('user-set')).textContent).toBe('ss-agents');
    await userEvent.click(screen.getByRole('button', { name: 'assign-team' }));
    await waitFor(() => expect(assigned.ids).toEqual(['ss-agents']));
    expect(post).not.toHaveBeenCalled();
  });

  it('does not reuse a set that carries the name but grants more', async () => {
    sets = [...systemSets(), ps('ss-wide', ['spaces.agents:open', 'assets:read'])];
    post.mockImplementation(async () => {
      const created = agentsSet();
      sets = [...sets, created];
      return { data: created };
    });
    renderScreen();
    await userEvent.click(await screen.findByRole('button', { name: 'assign-user' }));
    await waitFor(() => expect(assigned.ids).toEqual(['ss-agents']));
    expect(post).toHaveBeenCalledTimes(1);
  });

  it('two administrators adding first at once settle on one set; the loser archives its own', async () => {
    sets = systemSets();
    const mine = ps('ss-mine', ['spaces.agents:open'], '9');
    const theirs = ps('ss-theirs', ['spaces.agents:open'], '1');
    let lists = 0;
    get.mockImplementation(async (path: string) => {
      if (path.startsWith('permissions?')) {
        lists += 1;
        const items = lists <= 2 ? systemSets() : [...systemSets(), mine, theirs];
        return { data: { items, pagination: { hasMore: false, nextCursor: null } } };
      }
      if (path === 'permissions/ss-theirs') return { data: theirs };
      return route(path);
    });
    post.mockResolvedValue({ data: mine });
    del.mockResolvedValue(undefined);
    renderScreen();
    await userEvent.click(await screen.findByRole('button', { name: 'assign-user' }));
    await waitFor(() => expect(assigned.ids).toEqual(['ss-theirs']));
    expect(del).toHaveBeenCalledWith('permissions/ss-mine');
  });

  it('goes on with the winner and names the second set when it cannot be archived', async () => {
    sets = systemSets();
    const mine = ps('ss-mine', ['spaces.agents:open'], '9');
    const theirs = ps('ss-theirs', ['spaces.agents:open'], '1');
    let lists = 0;
    get.mockImplementation(async (path: string) => {
      if (path.startsWith('permissions?')) {
        lists += 1;
        const items = lists <= 2 ? systemSets() : [...systemSets(), mine, theirs];
        return { data: { items, pagination: { hasMore: false, nextCursor: null } } };
      }
      if (path === 'permissions/ss-theirs') return { data: theirs };
      return route(path);
    });
    post.mockResolvedValue({ data: mine });
    del.mockRejectedValue(new Error('403'));
    renderScreen();
    await userEvent.click(await screen.findByRole('button', { name: 'assign-user' }));
    await waitFor(() => expect(assigned.ids).toEqual(['ss-theirs']));
    expect(toastMock.warning).toHaveBeenCalledTimes(1);
    expect(String(toastMock.warning.mock.calls[0][0])).toContain('ss-mine');
    expect(String(toastMock.warning.mock.calls[0][0])).toMatch(/second access set/i);
  });

  it('stops with a message when the set was archived in between and no live one exists', async () => {
    // The list still shows the set (it can be seconds old); the detail read says archived.
    statusOf = { 'ss-agents': 'archived' };
    let lists = 0;
    get.mockImplementation(async (path: string) => {
      if (path.startsWith('permissions?')) {
        lists += 1;
        const items = lists <= 2 ? [...systemSets(), agentsSet()] : systemSets();
        return { data: { items, pagination: { hasMore: false, nextCursor: null } } };
      }
      return route(path);
    });
    post.mockRejectedValue(new Error('not reached'));
    renderScreen();
    await userEvent.click(await screen.findByRole('button', { name: 'assign-user' }));
    await waitFor(() => expect(toastMock.error).toHaveBeenCalled());
    expect(String(toastMock.error.mock.calls[0][0])).toMatch(/archived/i);
    expect(assigned.ids).toEqual([]);
    expect(post).not.toHaveBeenCalled();
  });

  it('says so when the set cannot be created, and assigns nothing', async () => {
    sets = systemSets();
    post.mockRejectedValue(new Error('name exists'));
    renderScreen();
    await userEvent.click(await screen.findByRole('button', { name: 'assign-user' }));
    await waitFor(() => expect(toastMock.error).toHaveBeenCalled());
    expect(String(toastMock.error.mock.calls[0][0])).toMatch(/could not set up access/i);
    expect(assigned.ids).toEqual([]);
  });

  it('shows a load error when the sets cannot be read', async () => {
    setsRefused = true;
    renderScreen();
    expect((await screen.findByTestId('space-load-error')).textContent).toMatch(/could not load/i);
    expect(screen.queryByTestId('user-panel')).toBeNull();
  });
});

describe("the size warning, from each member's real role", () => {
  it('the fixture lists are the real system sets (the test is not vacuous)', () => {
    expect(claimBytes(EDITOR)).toBe(1957);
    expect(claimBytes(VIEWER)).toBe(563);
    expect(claimBytes(ADMIN)).toBe(3);
  });

  it('shows nothing for a Viewer given one Space', async () => {
    assignedUsers = ['u1'];
    roles = { u1: 'viewer' };
    renderScreen();
    await noWarningAfterMeasuring();
  });

  it('shows nothing for an administrator given one Space', async () => {
    assignedUsers = ['u1'];
    roles = { u1: 'admin' };
    renderScreen();
    await noWarningAfterMeasuring();
  });

  it('shows nothing for a member whose role is none', async () => {
    assignedUsers = ['u1'];
    roles = { u1: 'none' };
    renderScreen();
    await noWarningAfterMeasuring();
  });

  it('shows the near warning for an Editor (1,957 bytes plus the Space) with the near text', async () => {
    assignedUsers = ['u1'];
    roles = { u1: 'editor' };
    renderScreen();
    const w = await warning();
    expect(w.getAttribute('role')).toBe('alert');
    expect(w.textContent).toContain('ada@x.io');
    expect(w.textContent).toMatch(/close to the 2048-byte limit/);
    expect(w.textContent).not.toMatch(/would pass/);
  });

  it('shows the over text for a member past 2,048 bytes', async () => {
    assignedUsers = ['u1'];
    roles = { u1: 'viewer' };
    sets = [...systemSets(), agentsSet(), ps('big', padTo(['assets:read'], 2100))];
    usersBySet = { big: ['u1'] };
    renderScreen();
    const w = await warning();
    expect(w.textContent).toMatch(/would pass the 2048-byte limit/);
    expect(w.textContent).not.toMatch(/close to/);
  });

  it('warns at 100 bytes left and not at 101 (a Viewer plus a direct set)', async () => {
    // The member's whole claim, with the Space's grant, is exactly the target.
    const base = [...VIEWER, 'spaces.agents:open'];
    for (const [target, warns] of [
      [1948, true],
      [1947, false],
    ] as const) {
      get.mockReset();
      get.mockImplementation(async (path: string) => route(path));
      const filler = padTo(base, target).filter((s) => !base.includes(s));
      sets = [...systemSets(), agentsSet(), ps('mid', filler)];
      usersBySet = { mid: ['u1'] };
      assignedUsers = ['u1'];
      roles = { u1: 'viewer' };
      const view = renderScreen();
      if (warns) await warning();
      else await noWarningAfterMeasuring();
      view.unmount();
    }
  });

  it('counts the sets a member holds directly, on top of the role', async () => {
    sets = [...systemSets(), agentsSet(), ps('direct-big', padTo(['assets:read'], 2000))];
    assignedUsers = ['u1'];
    usersBySet = { 'direct-big': ['u1'] };
    roles = { u1: 'viewer' };
    renderScreen();
    expect((await warning()).textContent).toContain('ada@x.io');
  });

  it('counts the sets a Team gives the member', async () => {
    sets = [...systemSets(), agentsSet(), ps('team-set', padTo(['assets:read'], 2000))];
    assignedUsers = ['u1'];
    roles = { u1: 'viewer' };
    get.mockImplementation(async (path: string) => {
      if (path.startsWith('teams?memberId=')) return { data: { items: [{ teamId: 'tm' }] } };
      if (path === 'permissions/teams/tm/sets') return { data: { permissionSetIds: ['team-set'] } };
      return route(path);
    });
    renderScreen();
    expect((await warning()).textContent).toContain('ada@x.io');
  });

  it("a member in two Teams has both Teams' sets counted once", async () => {
    sets = [
      ...systemSets(),
      agentsSet(),
      ps('team-a', padTo(['assets:read'], 1200)),
      ps('team-b', ['users:read']),
    ];
    assignedUsers = ['u1'];
    roles = { u1: 'viewer' };
    get.mockImplementation(async (path: string) => {
      if (path.startsWith('teams?memberId=')) {
        return { data: { items: [{ teamId: 'a' }, { teamId: 'b' }] } };
      }
      if (path === 'permissions/teams/a/sets')
        return { data: { permissionSetIds: ['team-a', 'team-b'] } };
      if (path === 'permissions/teams/b/sets') return { data: { permissionSetIds: ['team-b'] } };
      return route(path);
    });
    renderScreen();
    // 563 (Viewer) + 1,200ish + a little: under the margin, so no warning.
    await noWarningAfterMeasuring();
  });

  it("shows for a user picked but not yet assigned, by that user's own role", async () => {
    roles = { u9: 'editor' };
    renderScreen();
    await userEvent.click(await screen.findByRole('button', { name: 'pick-user' }));
    expect((await warning()).textContent).toContain('new@x.io');
  });

  it('shows nothing for a picked Viewer', async () => {
    roles = { u9: 'viewer' };
    renderScreen();
    await userEvent.click(await screen.findByRole('button', { name: 'pick-user' }));
    await noWarningAfterMeasuring();
  });

  it('shows for the members of a Team picked but not yet assigned', async () => {
    teamMembers = ['u9'];
    roles = { u9: 'editor' };
    renderScreen();
    await userEvent.click(await screen.findByRole('button', { name: 'pick-team' }));
    expect((await warning()).textContent).toContain('new@x.io');
  });
});

describe('a measure that could not be made is said, never silent', () => {
  it('names the people who could not be measured', async () => {
    assignedUsers = ['u1', 'u2'];
    roles = { u1: 'viewer', u2: 'viewer' };
    memberTeamsRefused = ['u1'];
    renderScreen();
    const note = await screen.findByTestId('space-size-unmeasured');
    expect(note.textContent).toMatch(/could not measure 1 person/i);
    expect(note.textContent).toContain('ada@x.io');
    expect(note.textContent).not.toContain('bob@x.io');
  });

  it("says it for everyone when a set's user list is refused", async () => {
    assignedUsers = ['u1', 'u2'];
    roles = { u1: 'viewer', u2: 'viewer' };
    get.mockImplementation(async (path: string) => {
      if (path === 'permissions/system-editor/users') throw new Error('500');
      return route(path);
    });
    renderScreen();
    expect((await screen.findByTestId('space-size-unmeasured')).textContent).toMatch(
      /could not measure 2 people/i
    );
    expect(screen.queryByTestId('space-size-warning')).toBeNull();
  });

  it('says so when the roles cannot be read, and measures everyone as an Editor', async () => {
    assignedUsers = ['u1'];
    rolesRefused = true;
    renderScreen();
    expect((await screen.findByTestId('space-size-roles-assumed')).textContent).toMatch(
      /roles could not be read/i
    );
    expect((await warning()).textContent).toContain('ada@x.io');
  });

  it("says so when a Team's members cannot be read", async () => {
    get.mockImplementation(async (path: string) => {
      if (path === 'teams/big-team/members') throw new Error('403');
      return route(path);
    });
    renderScreen();
    await userEvent.click(await screen.findByRole('button', { name: 'pick-team' }));
    expect((await screen.findByTestId('space-size-teams-unread')).textContent).toContain(
      'big-team'
    );
  });

  it('says "first 50 of 60 measured" for a Team of 60', async () => {
    teamMembers = Array.from({ length: 60 }, (_, i) => `m${i}`);
    roles = Object.fromEntries(teamMembers.map((id) => [id, 'viewer']));
    renderScreen();
    await userEvent.click(await screen.findByRole('button', { name: 'pick-team' }));
    expect((await screen.findByTestId('space-size-truncated')).textContent).toMatch(
      /first 50 of 60 people measured/i
    );
    const reads = get.mock.calls.filter((c) => String(c[0]).startsWith('teams?memberId='));
    expect(reads.length).toBeLessThanOrEqual(50);
  });

  it('a Team of 50 is not called cut', async () => {
    teamMembers = Array.from({ length: 50 }, (_, i) => `m${i}`);
    roles = Object.fromEntries(teamMembers.map((id) => [id, 'viewer']));
    renderScreen();
    await userEvent.click(await screen.findByRole('button', { name: 'pick-team' }));
    await waitFor(() =>
      expect(get.mock.calls.some((c) => String(c[0]) === 'teams/big-team/members')).toBe(true)
    );
    await new Promise((r) => setTimeout(r, 60));
    expect(screen.queryByTestId('space-size-truncated')).toBeNull();
  });
});

describe('the French strings', () => {
  const keys = (o: Record<string, unknown>) =>
    Object.keys(o)
      .filter((k) => k.startsWith('ASSIGN_'))
      .sort();
  const spaces = (l: unknown) => (l as { SPACES: Record<string, string> }).SPACES;

  it('say the one-hour notice in French', () => {
    expect(spaces(fr).ASSIGN_DELAY_NOTICE).toMatch(/une heure/);
  });

  it('have every key the English block has, with the same placeholders', () => {
    expect(keys(spaces(fr))).toEqual(keys(spaces(en)));
    const holes = (s: string) => [...s.matchAll(/\{\{(\w+)\}\}/g)].map((m) => m[1]).sort();
    for (const k of keys(spaces(en))) expect(holes(spaces(fr)[k])).toEqual(holes(spaces(en)[k]));
  });
});
