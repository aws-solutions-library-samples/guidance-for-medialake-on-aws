/**
 * The starter Space (extensions/spaces/starter): it loads at /s/starter/ for a user holding
 * its entry permission, uses an item from each SDK entry point, is marked as an example, and
 * ships English and French for the text it shows.
 *
 * The real registry, Space route and frame are used; only the API (a fixture fetch) and the
 * shell's side services are replaced.
 */
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { act, fireEvent, render, screen } from '@testing-library/react';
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
// The chat panel needs the shell's chat runtime; its own tests cover it.
vi.mock('@/features/chat', async (original) => ({
  ...(await original<object>()),
  ChatPanel: () => <aside data-testid="chat-panel" />,
}));

// jsdom has no layout, so the virtual grid would render no rows; its own tests cover it.
vi.mock('@/shared/components/cards', async (original) => ({
  ...(await original<object>()),
  VirtualCardGrid: ({
    items,
    renderCard,
    onOpen,
  }: {
    items: { id: string; filename: string }[];
    renderCard: (item: never, onPress: () => void) => React.ReactNode;
    onOpen?: (item: never) => void;
  }) => (
    <div>
      {items.map((item) => (
        <div key={item.id}>
          {renderCard(item as never, () => {})}
          <button type="button" onClick={() => onOpen?.(item as never)}>
            open {item.id}
          </button>
        </div>
      ))}
    </div>
  ),
}));
// The player files are lazy and heavy; the dialog test needs only to see one mounted.
vi.mock('@/features/asset-detail/components/players/video/OmakaseVideoPlayer', () => ({
  OmakaseVideoPlayer: () => <div data-testid="video-player" />,
}));

import { SpaceFrame } from '@/features/spaces/components/SpaceFrame';
import { SpaceRoute } from '@/features/spaces/components/SpaceRoute';
import { spaceRegistry } from '@/features/spaces/registry';
import { resetSpaceLoads } from '@/features/spaces/spaceLoads';
import { installMockApi } from '../stories/mockApi';
import { allExports } from './sdkSurface';
import { NON_CODE_EXTENSIONS, SCRIPT_EXTENSIONS } from '../../../scripts/sync-spaces.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const STARTER = join(HERE, '../../../../extensions/spaces/starter/1.0.0');
const read = (path: string) => readFileSync(join(STARTER, path), 'utf8');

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

const file = {
  documentKind: 'asset',
  assetId: 'a-1',
  title: 'Interview take 2',
  assetType: 'video',
  format: 'mp4',
  createdAt: '2025-06-15T09:00:00Z',
  updatedAt: '2025-06-15T10:00:00Z',
  proxyPath: '/media/proxy/a-1.mp4',
};
/** The first load imports the SDK's media and chat code, which takes a few seconds. */
const SLOW = { timeout: 45_000 };
const unplayable = { ...file, assetId: 'a-2', title: 'No proxy yet', proxyPath: undefined };
const PAGE = { hasMore: false, nextCursor: null };

let uninstall: () => void;
beforeEach(() => {
  resetSpaceLoads();
  uninstall = installMockApi([
    { match: /^POST \/v1\/search/, data: { items: [file, unplayable], pagination: PAGE } },
    {
      match: /^GET \/v1\/me\/spaces\/starter\/prefs\/compact/,
      data: { key: 'compact', value: false },
    },
    { match: /^PUT \/v1\/me\/spaces\/starter\/prefs\/compact/, data: {} },
    { match: /^PUT \/v1\/me\/spaces\/shell\//, data: {} },
  ]);
});
afterEach(async () => {
  uninstall();
  await act(async () => {
    await i18n.changeLanguage('en');
  });
});

describe('the starter Space loads at /s/starter/', () => {
  it('opens for a holder of spaces.starter:open and shows its content', async () => {
    renderAt('/s/starter/', ['spaces.starter:open', 'assets:read', 'search:read']);
    expect(await screen.findByRole('heading', { name: 'Starter' }, SLOW)).toBeInTheDocument();
    expect(screen.getByText('Example')).toBeInTheDocument(); // the example mark, from `ui`
    expect(await screen.findByText('Interview take 2', {}, SLOW)).toBeInTheDocument(); // `data` + `media`
    expect(screen.getByTestId('chat-panel')).toBeInTheDocument(); // `agents`
    expect(screen.getByRole('button', { name: 'Compact cards' })).toBeInTheDocument(); // `shell`
  }, 60_000);

  it('does not open without the entry permission', async () => {
    renderAt('/s/starter/', ['assets:read', 'spaces.agents:open']);
    expect(await screen.findByText('SPACES.NO_ACCESS_TITLE')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Starter' })).toBeNull();
  });

  it('shows the French text when the language is French', async () => {
    await act(async () => {
      await i18n.changeLanguage('fr');
    });
    renderAt('/s/starter/', ['spaces.starter:open', 'assets:read', 'search:read']);
    expect(await screen.findByRole('heading', { name: 'Démarrage' }, SLOW)).toBeInTheDocument();
    expect(screen.getByText('Exemple')).toBeInTheDocument();
  });
});

describe('playing a file from the starter', () => {
  const open = ['spaces.starter:open', 'assets:read', 'search:read'];

  it('pressing a card opens the dialog with the video player', async () => {
    renderAt('/s/starter/', open);
    fireEvent.click(await screen.findByRole('button', { name: 'open a-1' }, SLOW));
    expect(await screen.findByRole('dialog', {}, SLOW)).toBeInTheDocument();
    expect(await screen.findByTestId('video-player', {}, SLOW)).toBeInTheDocument();
  }, 60_000);

  it('says so when a file has nothing to play', async () => {
    renderAt('/s/starter/', open);
    fireEvent.click(await screen.findByRole('button', { name: 'open a-2' }, SLOW));
    expect(await screen.findByText('This file cannot be played.')).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).toBeNull();
  }, 60_000);

  it('says so in French', async () => {
    await act(async () => {
      await i18n.changeLanguage('fr');
    });
    renderAt('/s/starter/', open);
    fireEvent.click(await screen.findByRole('button', { name: 'open a-2' }, SLOW));
    expect(await screen.findByText('Ce fichier ne peut pas être lu.')).toBeInTheDocument();
  }, 60_000);
});

describe('the starter Space as a package', () => {
  const sources = (dir: string): string[] =>
    readdirSync(dir).flatMap((name) => {
      const full = join(dir, name);
      return statSync(full).isDirectory() ? sources(full) : /\.tsx?$/.test(name) ? [full] : [];
    });

  it('uses at least one item from each of the five entry points', () => {
    const text = sources(join(STARTER, 'src'))
      .map((f) => readFileSync(f, 'utf8'))
      .join('\n');
    for (const entry of ['ui', 'media', 'data', 'shell', 'agents']) {
      expect(text, entry).toMatch(new RegExp(`from '@medialake/spaces-sdk/${entry}'`));
    }
  });

  it('is marked as an example, and is a first-party id', () => {
    const manifest = JSON.parse(read('space-manifest.json'));
    expect(manifest.example).toBe(true);
    expect(manifest.id).toBe('starter');
    const ids = readFileSync(join(STARTER, '../../first-party.yaml'), 'utf8');
    expect(ids).toMatch(/^\s+- starter\s*$/m);
  });

  it('ships English and French with the same keys', () => {
    const keys = (value: unknown, prefix = ''): string[] =>
      Object.entries(value as Record<string, unknown>).flatMap(([k, v]) =>
        typeof v === 'object' && v !== null ? keys(v, `${prefix}${k}.`) : [`${prefix}${k}`]
      );
    const en = keys(JSON.parse(read('locales/en.json'))).sort();
    const fr = keys(JSON.parse(read('locales/fr.json'))).sort();
    expect(fr).toEqual(en);
    expect(en.length).toBeGreaterThan(5);
  });

  it('every key the source uses is in en.json', () => {
    const en = JSON.parse(read('locales/en.json'));
    const has = (key: string) =>
      key
        .split('.')
        .reduce<unknown>((o, k) => (o as Record<string, unknown> | undefined)?.[k], en) !==
      undefined;
    const used = sources(join(STARTER, 'src')).flatMap((f) =>
      [...readFileSync(f, 'utf8').matchAll(/\bt\('([A-Z_.]+)'/g)].map((m) => m[1])
    );
    expect(used.length).toBeGreaterThan(5);
    expect(used.filter((k) => !has(k))).toEqual([]);
  });
});

describe('the authoring guide', () => {
  const guide = readFileSync(join(STARTER, '../../AUTHORING.md'), 'utf8').replace(/\s+/g, ' ');

  it('sits beside the Spaces folder and names the five entry points', () => {
    for (const entry of ['ui', 'media', 'data', 'shell', 'agents'])
      expect(guide).toContain(`@medialake/spaces-sdk/${entry}`);
  });

  it('says what api reaches and what the preference hook binds', () => {
    expect(guide).not.toMatch(/cannot reach another Space's items/);
    expect(guide).toMatch(/`api` can call any route the signed-in user may call/);
    expect(guide).toMatch(/does not stop a Space from calling `api` for another Space's items/);
  });

  it('lists every file kind the sync step accepts, and says what it refuses', () => {
    for (const ext of [...SCRIPT_EXTENSIONS, ...NON_CODE_EXTENSIONS])
      expect(guide, ext).toContain(`\`.${ext}\``);
    for (const refused of [
      'package.json',
      'tsconfig*.json',
      'postcss.config.*',
      '@plugin',
      'no extension',
    ])
      expect(guide, refused).toContain(refused);
    expect(guide).not.toMatch(/The rule closes imports/);
    expect(guide).toContain('Any other name draws a generic grid icon');
    // The limit, in the sense of the approved design: mistakes, not a hostile author.
    expect(guide).toContain('guard against mistakes, not against a hostile author');
    expect(guide).toContain('ships code to every user of the deployment');
    // Fonts and .txt are named as kinds that fail the build.
    for (const word of ['`.woff`', '`.ttf`', '`.txt`', 'The list is closed'])
      expect(guide).toContain(word);
    // The deploy build runs no lint, so the sync step scans imports and network calls.
    expect(guide).toContain('The deploy build runs no lint');
    expect(guide).not.toContain('belongs to a later ticket');
    expect(guide).toContain('it scans every script file it copies');
    expect(guide).toContain(
      'A comment or a quoted text that holds one of those words is not refused'
    );
    expect(guide).toContain('so a type error in a Space fails the deploy');
    expect(guide).toContain('`frontend/tsconfig.build.json`, which leaves out test files');
    expect(guide).toContain('are checked by `pnpm typecheck`, not by the deploy build');
    // What the scan leaves out and what it refuses by mistake.
    expect(guide).toContain('It does not cover `import.meta.glob` or `new Worker(new URL(...))`');
    expect(guide).toContain('only named `fetch` is accepted');
    expect(guide).toContain('so put such text in a string');
    // The stylesheet sentence names the comment spellings and the application-CSS limit.
    expect(guide).toContain('`@plu/**/gin`');
    expect(guide).toContain('A stylesheet that imports an application stylesheet is not refused');
  });

  it('is listed in extensions/README.md', () => {
    const readme = readFileSync(join(STARTER, '../../../README.md'), 'utf8');
    expect(readme).toContain('(spaces/AUTHORING.md)');
  });

  it('names every export of every entry point', () => {
    const missing = Object.values(allExports())
      .flat()
      .filter((name) => !guide.includes(`\`${name}`));
    expect(missing).toEqual([]);
  });
});
