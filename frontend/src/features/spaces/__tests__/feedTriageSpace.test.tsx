/**
 * The feed-triage example Space (extensions/spaces/feed-triage): loads at /s/feed-triage/ for
 * a holder of its entry permission, shows fixture posts with yes-or-no decisions, has an import
 * button that says it is not connected and makes no network call, is marked as an example, and
 * ships English and French with the same keys.
 */
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import {
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
} from '@tanstack/react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { UserContext } from '@/authorization';
import type { MediaLakeUser } from '@/authorization';
import i18n from '@/i18n/i18n';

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

import { SpaceFrame } from '@/features/spaces/components/SpaceFrame';
import { SpaceRoute } from '@/features/spaces/components/SpaceRoute';
import { spaceRegistry } from '@/features/spaces/registry';
import { resetSpaceLoads } from '@/features/spaces/spaceLoads';
import { installMockApi } from '@/spaces-sdk/stories/mockApi';

const HERE = dirname(fileURLToPath(import.meta.url));
const FEED = join(HERE, '../../../../../extensions/spaces/feed-triage/1.0.0');
const read = (path: string) => readFileSync(join(FEED, path), 'utf8');
const OPEN = ['spaces.feed-triage:open'];
const SLOW = { timeout: 45_000 };

function renderAt(path: string, scopes: string[]) {
  const user: MediaLakeUser = { userId: 'u1', tenantId: 't1', email: 'u@example.com', scopes };
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const root = createRootRoute({
    component: () => (
      <QueryClientProvider client={client}>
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
      return <SpaceRoute spaceId={spaceId} subpath={_splat ?? ''} registry={spaceRegistry} />;
    },
  });
  const router = createRouter({
    routeTree: root.addChildren([space]),
    history: createMemoryHistory({ initialEntries: [path] }),
  });
  render(<RouterProvider router={router} />);
}

let uninstall: () => void;
let fetchSpy: ReturnType<typeof vi.fn>;
beforeEach(() => {
  resetSpaceLoads();
  uninstall = installMockApi([{ match: /^PUT \/v1\/me\/spaces\/shell\//, data: {} }]);
  fetchSpy = vi.fn(globalThis.fetch);
  globalThis.fetch = fetchSpy as unknown as typeof fetch;
});
afterEach(async () => {
  uninstall();
  await act(async () => {
    await i18n.changeLanguage('en');
  });
});

const summary = () => screen.getByTestId('summary').textContent;
/** The buttons are off until the stored picks are read; wait for that. */
const picksRead = () =>
  vi.waitFor(() =>
    expect(screen.getByRole('button', { name: 'Yes to this post by Harbor Desk' })).toBeEnabled()
  );

describe('the feed-triage Space loads at /s/feed-triage/', () => {
  it('opens for a holder of its entry permission and shows the fixture posts', async () => {
    renderAt('/s/feed-triage/', OPEN);
    expect(await screen.findByRole('heading', { name: 'Feed triage' }, SLOW)).toBeInTheDocument();
    expect(screen.getByText('Example')).toBeInTheDocument();
    expect(screen.getByText('Harbor Desk')).toBeInTheDocument();
    expect(screen.getByText('Drone shots of the flood barrier, three angles.')).toBeInTheDocument();
    expect(summary()).toBe('Yes: 0 · No: 0 · Not decided: 4');
  }, 60_000);

  it('does not open without the entry permission', async () => {
    renderAt('/s/feed-triage/', ['spaces.agents:open']);
    expect(await screen.findByText('SPACES.NO_ACCESS_TITLE')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Feed triage' })).toBeNull();
  });

  it('shows the French text when the language is French', async () => {
    await act(async () => {
      await i18n.changeLanguage('fr');
    });
    renderAt('/s/feed-triage/', OPEN);
    expect(await screen.findByRole('heading', { name: 'Tri du fil' }, SLOW)).toBeInTheDocument();
    expect(screen.getByText('Exemple')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Importer un fil (non connecté)' })).toBeVisible();
  }, 60_000);
});

describe('yes-or-no decisions', () => {
  it('records a yes, a no, and a changed mind, and counts them', async () => {
    renderAt('/s/feed-triage/', OPEN);
    await screen.findByRole('heading', { name: 'Feed triage' }, SLOW);
    await picksRead();
    fireEvent.click(screen.getByRole('button', { name: 'Yes to this post by Harbor Desk' }));
    fireEvent.click(screen.getByRole('button', { name: 'No to this post by Studio Nine' }));
    expect(summary()).toBe('Yes: 1 · No: 1 · Not decided: 2');
    fireEvent.click(screen.getByRole('button', { name: 'No to this post by Harbor Desk' }));
    expect(summary()).toBe('Yes: 0 · No: 2 · Not decided: 2');
    expect(screen.getByRole('button', { name: 'No to this post by Harbor Desk' })).toHaveAttribute(
      'aria-pressed',
      'true'
    );
    expect(screen.getByRole('button', { name: 'Yes to this post by Harbor Desk' })).toHaveAttribute(
      'aria-pressed',
      'false'
    );
  }, 60_000);
});

describe('the picks are kept with useSpacePreference', () => {
  const PICKS = /^GET \/v1\/me\/spaces\/feed-triage\/prefs\/picks/;
  let picksSent: unknown[] = [];
  let holdPicksRead: Promise<void> | null = null;
  afterEach(() => {
    holdPicksRead = null;
  });
  /** A new fixture table with a fetch spy over it that keeps the bodies of picks writes. */
  const install = (responses: Parameters<typeof installMockApi>[0]) => {
    uninstall();
    uninstall = installMockApi(responses);
    picksSent = [];
    const mock = globalThis.fetch;
    fetchSpy = vi.fn(
      async (input: Parameters<typeof fetch>[0], init?: Parameters<typeof fetch>[1]) => {
        const request = input instanceof Request ? input : null;
        const method = (request?.method ?? init?.method ?? 'GET').toUpperCase();
        if (
          method === 'PUT' &&
          String(request?.url ?? input).includes('/feed-triage/prefs/picks')
        ) {
          const text = request ? await request.clone().text() : String(init?.body ?? '');
          picksSent.push(JSON.parse(text).value);
        }
        if (
          method === 'GET' &&
          holdPicksRead &&
          String(request?.url ?? input).includes('/prefs/picks')
        ) {
          await holdPicksRead;
        }
        return mock(input, init);
      }
    );
    globalThis.fetch = fetchSpy as unknown as typeof fetch;
  };
  const reinstall = (picks: { data: unknown }) =>
    install([
      { match: /^PUT \/v1\/me\/spaces\/shell\//, data: {} },
      { match: PICKS, ...picks },
    ]);

  it('stores a pick, and shows it again after the Space is left and opened', async () => {
    install([{ match: /^PUT \/v1\/me\/spaces\/(shell|feed-triage)\//, data: {} }]);
    renderAt('/s/feed-triage/', OPEN);
    await screen.findByRole('heading', { name: 'Feed triage' }, SLOW);
    await picksRead();
    fireEvent.click(screen.getByRole('button', { name: 'Yes to this post by Harbor Desk' }));
    fireEvent.click(screen.getByRole('button', { name: 'No to this post by Studio Nine' }));
    await vi.waitFor(() => expect(picksSent.length).toBeGreaterThanOrEqual(2));
    const stored = picksSent[picksSent.length - 1];
    expect(stored).toEqual({ 'p-1': 'yes', 'p-2': 'no' });

    cleanup();
    reinstall({ data: { key: 'picks', value: stored } });
    renderAt('/s/feed-triage/', OPEN);
    await screen.findByRole('heading', { name: 'Feed triage' }, SLOW);
    await vi.waitFor(() => expect(summary()).toBe('Yes: 1 · No: 1 · Not decided: 2'));
    expect(screen.getByRole('button', { name: 'Yes to this post by Harbor Desk' })).toHaveAttribute(
      'aria-pressed',
      'true'
    );
  }, 60_000);

  it.each([
    ['text', 'junk'],
    ['an array', ['yes']],
    ['null', null],
    ['unknown posts and values', { 'p-1': 'maybe', zz: 'yes', 'p-2': { a: 1 } }],
  ])(
    'ignores a stored value that is %s',
    async (_name, value) => {
      reinstall({ data: { key: 'picks', value } });
      renderAt('/s/feed-triage/', OPEN);
      await screen.findByRole('heading', { name: 'Feed triage' }, SLOW);
      await act(async () => new Promise((resolve) => setTimeout(resolve, 100)));
      expect(summary()).toBe('Yes: 0 · No: 0 · Not decided: 4');
    },
    60_000
  );

  it('keeps only the good picks of a mixed stored value', async () => {
    reinstall({ data: { key: 'picks', value: { 'p-1': 'yes', 'p-2': 'maybe', zz: 'no' } } });
    renderAt('/s/feed-triage/', OPEN);
    await screen.findByRole('heading', { name: 'Feed triage' }, SLOW);
    await vi.waitFor(() => expect(summary()).toBe('Yes: 1 · No: 0 · Not decided: 3'));
    // The next pick stores the good picks and the new one, never the junk that was read.
    fireEvent.click(screen.getByRole('button', { name: 'No to this post by Archive Team' }));
    await vi.waitFor(() => expect(picksSent.length).toBeGreaterThanOrEqual(1));
    expect(picksSent[picksSent.length - 1]).toEqual({ 'p-1': 'yes', 'p-3': 'no' });
  }, 60_000);

  it('does not take a pick before the stored picks are read, so none is lost', async () => {
    let release!: () => void;
    holdPicksRead = new Promise<void>((resolve) => (release = resolve));
    reinstall({ data: { key: 'picks', value: { 'p-1': 'yes' } } });
    renderAt('/s/feed-triage/', OPEN);
    await screen.findByRole('heading', { name: 'Feed triage' }, SLOW);
    const button = screen.getByRole('button', { name: 'No to this post by Archive Team' });
    expect(button).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Yes to this post by Archive Team' })).toBeDisabled();
    fireEvent.click(button);
    expect(picksSent).toEqual([]);
    await act(async () => release());
    await vi.waitFor(() => expect(button).not.toBeDisabled());
    fireEvent.click(button);
    await vi.waitFor(() => expect(picksSent).toEqual([{ 'p-1': 'yes', 'p-3': 'no' }]));
  }, 60_000);

  it('says so when a pick cannot be saved, and still shows it', async () => {
    install([
      { match: /^PUT \/v1\/me\/spaces\/feed-triage\/prefs\/picks/, data: {}, status: 413 },
      { match: /^PUT \/v1\/me\/spaces\/shell\//, data: {} },
    ]);
    renderAt('/s/feed-triage/', OPEN);
    await screen.findByRole('heading', { name: 'Feed triage' }, SLOW);
    await picksRead();
    fireEvent.click(screen.getByRole('button', { name: 'Yes to this post by Harbor Desk' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Your picks could not be saved');
    expect(summary()).toBe('Yes: 1 · No: 0 · Not decided: 3');
  }, 60_000);
});

describe('the import button', () => {
  it('says it is not connected on the button, and again when pressed, with no network call', async () => {
    renderAt('/s/feed-triage/', OPEN);
    const button = await screen.findByRole(
      'button',
      { name: 'Import a feed (not connected)' },
      SLOW
    );
    expect(screen.queryByRole('status')).toBeNull();
    const before = fetchSpy.mock.calls.length;
    fireEvent.click(button);
    expect(screen.getByRole('status')).toHaveTextContent(
      'Not connected. This example has no feed source yet, so nothing was imported.'
    );
    expect(fetchSpy.mock.calls.length).toBe(before);
  }, 60_000);

  it('the source makes no network call of its own', () => {
    const files = (dir: string): string[] =>
      readdirSync(dir).flatMap((n) =>
        statSync(join(dir, n)).isDirectory() ? files(join(dir, n)) : [join(dir, n)]
      );
    const text = files(join(FEED, 'src'))
      .map((f) => readFileSync(f, 'utf8'))
      .join('\n');
    expect(text).not.toMatch(/\bfetch\s*\(|XMLHttpRequest|WebSocket|EventSource|\bapi\b/);
    expect(text).not.toMatch(/spaces-sdk\/(data|agents|media)/);
  });
});

describe('the feed-triage Space as a package', () => {
  it('is marked as an example and is a first-party id', () => {
    const manifest = JSON.parse(read('space-manifest.json'));
    expect(manifest.example).toBe(true);
    expect(manifest.id).toBe('feed-triage');
    expect(readFileSync(join(FEED, '../../first-party.yaml'), 'utf8')).toMatch(
      /^\s+- feed-triage\s*$/m
    );
  });

  it('imports only the SDK entry points, react and its own files', () => {
    const files = (dir: string): string[] =>
      readdirSync(dir).flatMap((n) =>
        statSync(join(dir, n)).isDirectory() ? files(join(dir, n)) : [join(dir, n)]
      );
    const specs = files(join(FEED, 'src')).flatMap((f) =>
      [...readFileSync(f, 'utf8').matchAll(/from '([^']+)'/g)].map((m) => m[1])
    );
    expect(specs.length).toBeGreaterThan(2);
    for (const s of specs) expect(s).toMatch(/^(react|\.\/.*|@medialake\/spaces-sdk\/(ui|shell))$/);
  });

  const keys = (value: unknown, prefix = ''): string[] =>
    Object.entries(value as Record<string, unknown>).flatMap(([k, v]) =>
      typeof v === 'object' && v !== null ? keys(v, `${prefix}${k}.`) : [`${prefix}${k}`]
    );

  it('ships English and French with the same keys', () => {
    const en = keys(JSON.parse(read('locales/en.json'))).sort();
    const fr = keys(JSON.parse(read('locales/fr.json'))).sort();
    expect(fr).toEqual(en);
    expect(en.length).toBeGreaterThan(10);
  });

  it('every key the source uses is in en.json', () => {
    const en = new Set(keys(JSON.parse(read('locales/en.json'))));
    const used = [...read('src/index.tsx').matchAll(/\bt\('([A-Z_.]+)'/g)].map((m) => m[1]);
    expect(used.length).toBeGreaterThan(10);
    expect(used.filter((k) => !en.has(k))).toEqual([]);
  });
});
