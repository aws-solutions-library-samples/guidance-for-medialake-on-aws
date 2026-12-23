/**
 * Through the Space route: the shell holds the active Space id for the API client while a
 * Space is open and drops it on leaving, and shows a notice naming the scopes the user lacks.
 */
import { useEffect } from 'react';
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
import { UserContext, usePermission } from '@/authorization';
import type { MediaLakeUser } from '@/authorization';
import en from '@/i18n/locales/en/common.json';
import fr from '@/i18n/locales/fr/common.json';
import { getActiveSpaceId } from '@/shared/api/activeSpace';
import { createSpaceRegistry } from '../registry';
import { useSpace } from '../context';
import type { SpaceManifest } from '../types';

const lang = vi.hoisted(() => ({ current: 'en' }));

vi.mock('@/i18n', () => ({
  // The real strings, so the test reads what a user would: key lookup and {{x}} fill-in.
  useI18n: () => ({
    t: (key: string, vars?: Record<string, string>) => {
      const table = (lang.current === 'fr' ? fr : en) as unknown as Record<
        string,
        Record<string, string>
      >;
      const [group, name] = key.split('.');
      const text = table[group]?.[name] ?? key;
      return text.replace(/\{\{(\w+)\}\}/g, (_m, v: string) => vars?.[v] ?? '');
    },
  }),
}));
vi.mock('../preferences', () => ({ rememberLastSpace: vi.fn() }));
vi.mock('@/features/config/components/TenantSwitcher', () => ({ TenantSwitcher: () => null }));
vi.mock('@/features/config/hooks/useTenantBranding', () => ({
  useTenantBranding: () => undefined,
}));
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

import { SpaceFrame } from '../components/SpaceFrame';
import { SpaceRoute } from '../components/SpaceRoute';
import { resetSpaceLoads } from '../spaceLoads';

const manifest = (id: string, scopes: string[]): SpaceManifest => ({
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

function Probe() {
  const space = useSpace();
  const { can } = usePermission();
  return (
    <div>
      <p>space {space.id}</p>
      <p>missing [{space.missingScopes.join(',')}]</p>
      <p>can read assets {String(can('read', 'Asset'))}</p>
      <p>can read agents {String(can('read', 'Agent'))}</p>
    </div>
  );
}

/** What the holder held when a child's first passive effect ran (where requests are made). */
const seenByFirstEffect: Array<string | null> = [];

function EffectProbe() {
  useEffect(() => {
    seenByFirstEffect.push(getActiveSpaceId());
  }, []);
  return <p>space probe</p>;
}

const SPACE_SCOPES: Record<string, string[]> = {
  agents: ['assets:read', 'agents:read'],
  library: [],
  slow: [], // its entry never finishes loading
  probe: [],
};

function renderAt(path: string, scopes: string[]) {
  const entries = Object.fromEntries(
    Object.keys(SPACE_SCOPES).map((id) => [
      `/src/spaces/${id}/src/index.tsx`,
      id === 'slow'
        ? () => new Promise(() => {})
        : async () => ({ default: id === 'probe' ? EffectProbe : Probe }),
    ])
  );
  const manifests = Object.fromEntries(
    Object.entries(SPACE_SCOPES).map(([id, s]) => [
      `/src/spaces/${id}/space-manifest.json`,
      async () => manifest(id, s),
    ])
  );
  const registry = createSpaceRegistry(entries as never, manifests as never);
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
    component: function C() {
      const { spaceId, _splat } = space.useParams();
      return <SpaceRoute spaceId={spaceId} subpath={_splat ?? ''} registry={registry} />;
    },
  });
  const home = createRoute({ getParentRoute: () => root, path: '/', component: () => null });
  const router = createRouter({
    routeTree: root.addChildren([space, home]),
    history: createMemoryHistory({ initialEntries: [path] }),
  });
  render(<RouterProvider router={router} />);
  return router;
}

beforeEach(() => {
  resetSpaceLoads();
  lang.current = 'en';
});

describe('the active Space id for the API client', () => {
  it('is held while a Space is open', async () => {
    renderAt('/s/agents/', ['*:*']);
    await screen.findByText('space agents');
    expect(getActiveSpaceId()).toBe('agents');
  });

  it('is set before the Space loads, so shell requests in the loading state carry it', async () => {
    renderAt('/s/slow/', ['*:*']);
    expect(await screen.findByLabelText(en.SPACES.LOADING)).toBeInTheDocument();
    expect(getActiveSpaceId()).toBe('slow');
  });

  it('is dropped when the user leaves the Space for a root path', async () => {
    const router = renderAt('/s/agents/', ['*:*']);
    await screen.findByText('space agents');
    await act(async () => {
      router.history.push('/');
    });
    // The test frame shows its own screen for a path that names no Space.
    await screen.findByText(en.SPACES.NO_ACCESS_TITLE);
    expect(getActiveSpaceId()).toBeNull();
  });

  it('follows the user from one Space to another', async () => {
    const router = renderAt('/s/agents/', ['*:*']);
    await screen.findByText('space agents');
    await act(async () => {
      router.history.push('/s/library/');
    });
    await screen.findByText('space library');
    expect(getActiveSpaceId()).toBe('library');
  });

  it.each([
    ['an unknown Space', '/s/nope/', ['*:*']],
    ['a Space the user may not open', '/s/agents/', ['spaces.library:open']],
  ])('is not set for %s', async (_n, path, scopes) => {
    renderAt(path, scopes);
    await screen.findByText(en.SPACES.NO_ACCESS_TITLE);
    expect(getActiveSpaceId()).toBeNull();
  });
});

describe('the id is set before a Space child makes its first request', () => {
  it('holds the id when the Space own first passive effect runs, also on a cached load', async () => {
    seenByFirstEffect.length = 0;
    const router = renderAt('/s/probe/', ['*:*']);
    await screen.findByText('space probe');
    await act(async () => {
      router.history.push('/s/library/');
    });
    await screen.findByText('space library');
    await act(async () => {
      router.history.push('/s/probe/'); // the load is cached now: the Space mounts at once
    });
    await screen.findByText('space probe');
    expect(seenByFirstEffect).toEqual(['probe', 'probe']);
  });
});

describe('missing scopes', () => {
  it('useSpace() lists the Space scopes the user lacks, in manifest order', async () => {
    renderAt('/s/agents/', ['spaces.agents:open', 'agents:read']);
    expect(await screen.findByText('missing [assets:read]')).toBeInTheDocument();
  });

  it('lists none when the user holds every scope of the Space', async () => {
    renderAt('/s/agents/', ['*:*']);
    expect(await screen.findByText('missing []')).toBeInTheDocument();
    expect(screen.queryByTestId('space-missing-scopes')).toBeNull();
  });

  it('lists none for a Space that declares no scope', async () => {
    renderAt('/s/library/', ['spaces.library:open']);
    expect(await screen.findByText('missing []')).toBeInTheDocument();
  });

  it('hides the control the missing scope would have allowed', async () => {
    renderAt('/s/agents/', ['spaces.agents:open', 'agents:read']);
    expect(await screen.findByText('can read assets false')).toBeInTheDocument();
    expect(screen.getByText('can read agents true')).toBeInTheDocument();
  });

  it('shows a notice that names the missing scopes and says to ask an administrator', async () => {
    renderAt('/s/agents/', ['spaces.agents:open']);
    const notice = await screen.findByTestId('space-missing-scopes');
    expect(notice).toHaveTextContent('assets:read');
    expect(notice).toHaveTextContent('agents:read');
    expect(notice).toHaveTextContent(en.SPACES.MISSING_SCOPES_TITLE);
    expect(notice).toHaveTextContent(/administrator/i);
    // Pinned by its own words, not only through the file the component reads.
    expect(notice).toHaveTextContent('Some access is missing');
    expect(notice).toHaveTextContent('Ask an administrator.');
    expect(notice).toHaveAttribute('role', 'status');
    // The scope names reach the page as one text node, not as markup.
    const body = notice.querySelectorAll('p')[1];
    expect(body.children).toHaveLength(0);
    expect(body.textContent).toContain('assets:read, agents:read');
    expect(screen.getByText('space agents')).toBeInTheDocument(); // the Space still renders
  });

  it('shows the notice in French', async () => {
    lang.current = 'fr';
    renderAt('/s/agents/', ['spaces.agents:open']);
    const notice = await screen.findByTestId('space-missing-scopes');
    expect(notice).toHaveTextContent(fr.SPACES.MISSING_SCOPES_TITLE);
    expect(notice).toHaveTextContent('Accès manquant');
    expect(notice).toHaveTextContent('assets:read');
    expect(notice).toHaveTextContent(/administrateur/i);
    expect(notice).not.toHaveTextContent(en.SPACES.MISSING_SCOPES_TITLE);
  });
});

describe('the notice strings', () => {
  const keys = ['MISSING_SCOPES_TITLE', 'MISSING_SCOPES_BODY'] as const;

  it.each(keys)('%s exists in English and French and differs between them', (key) => {
    expect(en.SPACES[key]).toBeTruthy();
    expect(fr.SPACES[key]).toBeTruthy();
    expect(fr.SPACES[key]).not.toBe(en.SPACES[key]);
  });

  it('the body takes the scope list in both languages', () => {
    expect(en.SPACES.MISSING_SCOPES_BODY).toContain('{{scopes}}');
    expect(fr.SPACES.MISSING_SCOPES_BODY).toContain('{{scopes}}');
  });
});
