/**
 * The Space route through the Space frame: entry check, lazy load, error boundary, context.
 *
 * A small router mirrors the app's shape (a frame with an outlet, and the `/s/$spaceId/$`
 * splat route), with a fake registry injected so nothing depends on the generated copy.
 */
import { act, render, screen } from '@testing-library/react';
import {
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
} from '@tanstack/react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { ReactNode } from 'react';
import { UserContext, usePermission } from '@/authorization';
import type { MediaLakeUser } from '@/authorization';
import { createSpaceRegistry, type SpaceRegistry } from '../registry';
import { useSpace } from '../context';
import type { SpaceManifest } from '../types';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }));
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));
vi.mock('@/features/config/api/configHooks', () => ({
  useMyTenants: () => ({ data: [] }),
  useActiveTenant: () => ({ data: { tenantId: 't1', name: 'Example News', role: 'admin' } }),
}));
vi.mock('@/features/notifications/components/NotificationBell', () => ({
  NotificationBell: () => <button type="button">bell</button>,
}));
// The profile in the bar needs the whole app (sign-in, profile); a stand-in is enough here.
vi.mock('@/features/spaces/components/ProfileButton', () => ({
  ProfileButton: () => <div data-testid="profile-button" />,
}));
vi.mock('@/features/tenants/components/TenantContextBanner', () => ({
  TenantContextBanner: () => null,
}));
vi.mock('@/features/config/components/TenantSwitcher', () => ({ TenantSwitcher: () => null }));
vi.mock('@/features/config/hooks/useTenantBranding', () => ({
  useTenantBranding: () => undefined,
}));

// The real preference hooks run; only the HTTP client is replaced.
const { get, put } = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn() }));
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, get, put } };
});

import { SpaceFrame } from '../components/SpaceFrame';
import { SpaceRoute } from '../components/SpaceRoute';
import { resetSpaceLoads } from '../spaceLoads';

const manifest = (id: string, scopes: string[] = []): SpaceManifest => ({
  id,
  name: id,
  icon: 'Sparkles',
  description: 'd',
  version: '1.0.0',
  entry: 'src/index.tsx',
  scopes,
  handles: [],
  example: false,
  accent: 'teal',
  tagline: 't',
});

function AgentsProbe() {
  const space = useSpace();
  const { can } = usePermission();
  return (
    <div>
      <p>space {space.id}</p>
      <p>subpath [{space.subpath}]</p>
      <p>can read assets {String(can('read', 'Asset'))}</p>
      <p>can delete assets {String(can('delete', 'Asset'))}</p>
      <button type="button" onClick={() => space.navigate('a/b')}>
        go deeper
      </button>
    </div>
  );
}

function Throws(): ReactNode {
  throw new Error('render boom');
}

function makeRegistry(extra: Record<string, () => Promise<unknown>> = {}): SpaceRegistry {
  const entries: Record<string, () => Promise<unknown>> = {
    '/src/spaces/agents/src/index.tsx': async () => ({ default: AgentsProbe }),
    '/src/spaces/library/src/index.tsx': async () => ({ default: () => <p>space library</p> }),
    '/src/spaces/broken-render/src/index.tsx': async () => ({ default: Throws }),
    '/src/spaces/broken-import/src/index.tsx': async () => {
      throw new Error('import boom');
    },
    ...extra,
  };
  const scopes: Record<string, string[]> = { agents: ['assets:read', 'chat:*'] };
  const manifests = Object.fromEntries(
    Object.keys(entries).map((path) => {
      const id = path.split('/')[3];
      return [`/src/spaces/${id}/space-manifest.json`, async () => manifest(id, scopes[id])];
    })
  );
  return createSpaceRegistry(entries as never, manifests as never);
}

function renderAt(path: string, scopes: string[], registry = makeRegistry()) {
  const user: MediaLakeUser = { userId: 'u1', tenantId: 't1', email: 'u@example.com', scopes };
  const root = createRootRoute({
    component: () => (
      <QueryClientProvider client={new QueryClient()}>
        <UserContext.Provider value={user}>
          <SpaceFrame />
        </UserContext.Provider>
      </QueryClientProvider>
    ),
  });
  const space = createRoute({
    getParentRoute: () => root,
    path: '/s/$spaceId/$',
    component: function SpaceRouteComponent() {
      const { spaceId, _splat } = space.useParams();
      return <SpaceRoute spaceId={spaceId} subpath={_splat ?? ''} registry={registry} />;
    },
  });
  const router = createRouter({
    routeTree: root.addChildren([space]),
    history: createMemoryHistory({ initialEntries: [path] }),
  });
  render(<RouterProvider router={router} />);
  return router;
}

const TOP_BAR = 'shell-top-bar';
const LAST_SPACE_PATH = 'me/spaces/shell/prefs/last-space';

beforeEach(() => {
  resetSpaceLoads();
  get.mockReset();
  put.mockReset();
  put.mockResolvedValue({});
});

describe('entry check', () => {
  it('opens Agents for a holder of spaces.agents:open', async () => {
    renderAt('/s/agents/', ['spaces.agents:open']);
    expect(await screen.findByText('space agents')).toBeInTheDocument();
    expect(screen.getByTestId(TOP_BAR)).toBeInTheDocument();
  });

  it('opens Agents for the tenant wildcard', async () => {
    renderAt('/s/agents/', ['*:*']);
    expect(await screen.findByText('space agents')).toBeInTheDocument();
  });

  it('opens Agents for spaces.*:open', async () => {
    renderAt('/s/agents/', ['spaces.*:open']);
    expect(await screen.findByText('space agents')).toBeInTheDocument();
  });

  it.each([
    ['no entry permission', ['assets:read']],
    ['only another Space', ['spaces.library:open']],
    ['the platform wildcard alone', ['platform.*:*']],
    ['empty claims', []],
    ['another action on the Space', ['spaces.agents:read']],
  ])('shows no access for %s', async (_name, scopes) => {
    renderAt('/s/agents/', scopes);
    expect(await screen.findByText('SPACES.NO_ACCESS_TITLE')).toBeInTheDocument();
    expect(screen.queryByText('space agents')).toBeNull();
    expect(screen.getByTestId(TOP_BAR)).toBeInTheDocument();
  });

  it('one Space entry permission opens that Space and not another', async () => {
    renderAt('/s/library/', ['spaces.agents:open']);
    expect(await screen.findByText('SPACES.NO_ACCESS_TITLE')).toBeInTheDocument();
  });

  it.each([
    ['an unknown Space id', '/s/nope/'],
    ['the id in another letter case', '/s/Agents/'],
    ['an id with two dots', '/s/agents..x/'],
    ['an id with a dot', '/s/agents.x/'],
    ['an encoded slash', '/s/agents%2Fx/'],
  ])('shows no access for %s, even to the tenant wildcard', async (_name, path) => {
    renderAt(path, ['*:*']);
    expect(await screen.findByText('SPACES.NO_ACCESS_TITLE')).toBeInTheDocument();
    expect(screen.queryByText('space agents')).toBeNull();
  });

  it('a percent-encoded id is checked as the id the router hands over, never another Space', async () => {
    renderAt('/s/%61gents/', ['spaces.library:open']);
    expect(await screen.findByText('SPACES.NO_ACCESS_TITLE')).toBeInTheDocument();
    expect(screen.queryByText('space library')).toBeNull();
  });

  it('/s/ alone names no Space and shows no access', async () => {
    renderAt('/s/', ['*:*']);
    expect(await screen.findByText('SPACES.NO_ACCESS_TITLE')).toBeInTheDocument();
  });
});

describe('paths below a Space', () => {
  it('opens at /s/agents with no trailing slash', async () => {
    renderAt('/s/agents', ['spaces.agents:open']);
    expect(await screen.findByText('space agents')).toBeInTheDocument();
    expect(screen.getByText('subpath []')).toBeInTheDocument();
  });

  it.each(['/S/agents/', '/S/agents'])(
    'opens Agents at %s inside the Space frame (the router matches the s segment without case)',
    async (path) => {
      renderAt(path, ['spaces.agents:open']);
      expect(await screen.findByText('space agents')).toBeInTheDocument();
      expect(screen.getByTestId('space-frame')).toBeInTheDocument();
    }
  );

  it('hands a subpath to the Space', async () => {
    renderAt('/s/agents/a/b', ['spaces.agents:open']);
    expect(await screen.findByText('subpath [a/b]')).toBeInTheDocument();
  });

  it('navigates inside the Space with useSpace().navigate', async () => {
    const router = renderAt('/s/agents/', ['spaces.agents:open']);
    await screen.findByText('space agents', {}, { timeout: 3000 });
    await act(async () => screen.getByRole('button', { name: 'go deeper' }).click());
    expect(router.state.location.pathname).toBe('/s/agents/a/b');
    expect(await screen.findByText('subpath [a/b]')).toBeInTheDocument();
  });
});

describe('Space scopes narrow the ability', () => {
  it('grants an action only when the claims and the Space scopes both do', async () => {
    renderAt('/s/agents/', ['*:*']);
    // The Space declares assets:read only, so the tenant wildcard cannot delete inside it.
    expect(await screen.findByText('can read assets true')).toBeInTheDocument();
    expect(screen.getByText('can delete assets false')).toBeInTheDocument();
  });

  it('a Space scope the user lacks grants nothing', async () => {
    renderAt('/s/agents/', ['spaces.agents:open']);
    expect(await screen.findByText('can read assets false')).toBeInTheDocument();
  });
});

describe('a Space that fails', () => {
  it('at import leaves the top bar standing', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    renderAt('/s/broken-import/', ['*:*']);
    expect(await screen.findByText(/Space:broken-import|error/i)).toBeInTheDocument();
    expect(screen.getByTestId(TOP_BAR)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'bell' })).toBeInTheDocument();
  });

  it('at render leaves the top bar standing', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    renderAt('/s/broken-render/', ['*:*']);
    expect(await screen.findByText(/Space:broken-render|error/i)).toBeInTheDocument();
    expect(screen.getByTestId(TOP_BAR)).toBeInTheDocument();
  });
});

describe('moving between Spaces and retrying', () => {
  it('resets the error boundary when the user goes from a failed Space to another one', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    const router = renderAt('/s/broken-render/', ['*:*']);
    await screen.findByText(/Space:broken-render|error/i);
    await act(async () => {
      router.history.push('/s/library/');
    });
    expect(await screen.findByText('space library')).toBeInTheDocument();
  });

  it('forgets a failed load, so the next visit to the Space tries again', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    let calls = 0;
    const registry = makeRegistry({
      '/src/spaces/flaky/src/index.tsx': async () => {
        calls += 1;
        if (calls === 1) throw new Error('first load fails');
        return { default: () => <p>space flaky</p> };
      },
    });
    const router = renderAt('/s/flaky/', ['*:*'], registry);
    await screen.findByText(/Space:flaky|error/i);
    expect(calls).toBe(1);
    await act(async () => {
      router.history.push('/s/library/');
    });
    await screen.findByText('space library');
    await act(async () => {
      router.history.push('/s/flaky/');
    });
    expect(await screen.findByText('space flaky')).toBeInTheDocument();
    expect(calls).toBe(2);
  });
});

describe('the Space frame', () => {
  it('carries the skip-link target and the logo, and names the one tenant after the logo', async () => {
    renderAt('/s/agents/', ['spaces.agents:open']);
    await screen.findByText('space agents');
    expect(document.getElementById('main-content')).not.toBeNull();
    expect(screen.getByTestId('shell-logo')).toHaveAttribute('href', '/spaces');
    expect(screen.getByTestId('shell-tenant-name').textContent).toBe('/Example News');
  });
});

describe('the last-used Space', () => {
  it('is remembered when a Space opens, once, under its id', async () => {
    renderAt('/s/agents/', ['spaces.agents:open']);
    expect(await screen.findByText('space agents')).toBeInTheDocument();
    expect(put).toHaveBeenCalledTimes(1);
    expect(put).toHaveBeenCalledWith(LAST_SPACE_PATH, { value: 'agents' });
  });

  it('is not written again when the user moves inside the Space', async () => {
    renderAt('/s/agents/', ['spaces.agents:open']);
    await screen.findByText('space agents');
    await act(async () => screen.getByText('go deeper').click());
    expect(await screen.findByText('subpath [a/b]')).toBeInTheDocument();
    expect(put).toHaveBeenCalledTimes(1);
  });

  it('is not written for a Space the user may not open, or an unknown one', async () => {
    renderAt('/s/agents/', ['spaces.library:open']);
    await screen.findByTestId(TOP_BAR);
    expect(put).not.toHaveBeenCalled();
  });

  it('is not written for a Space whose code fails to load (N1)', async () => {
    renderAt('/s/broken-import/', ['*:*']);
    expect(await screen.findByTestId(TOP_BAR)).toBeInTheDocument();
    await screen.findByText(/import boom|Space:broken-import|ERROR/i).catch(() => undefined);
    await act(async () => new Promise((resolve) => setTimeout(resolve, 30)));
    expect(put).not.toHaveBeenCalled();
  });

  it('is not written for a Space that throws while rendering (N1)', async () => {
    renderAt('/s/broken-render/', ['*:*']);
    expect(await screen.findByTestId(TOP_BAR)).toBeInTheDocument();
    await act(async () => new Promise((resolve) => setTimeout(resolve, 30)));
    expect(put).not.toHaveBeenCalled();
  });

  it('is not written for the reserved id', async () => {
    renderAt('/s/shell/', ['*:*']);
    await screen.findByTestId(TOP_BAR);
    expect(put).not.toHaveBeenCalled();
  });
});
