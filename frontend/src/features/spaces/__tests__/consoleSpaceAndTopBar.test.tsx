/**
 * The Console Space folder (`/s/console/` redirects to `/`) and the shell top bar's Spaces button
 * (opens `/spaces`) with the tenant switcher and bell the shell now owns.
 */
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import {
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
} from '@tanstack/react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { UserContext } from '@/authorization';
import type { MediaLakeUser } from '@/authorization';

const { get, put } = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn() }));
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, get, put } };
});
vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }));
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));
const tenantList = vi.hoisted(() => ({ data: [] as { tenantId: string }[] }));
vi.mock('@/features/config/api/configHooks', () => ({
  useMyTenants: () => tenantList,
  useActiveTenant: () => ({ data: { tenantId: 't1', name: 'Example News' } }),
}));
vi.mock('@/features/config/components/TenantSwitcher', () => ({
  // As the real chip: it shows only for a user with more than one tenant.
  TenantSwitcher: ({ look }: { look?: string }) =>
    tenantList.data.length > 1 ? <div data-testid="tenant-switcher" data-look={look} /> : null,
}));
const branding = vi.hoisted(() => vi.fn());
vi.mock('@/features/config/hooks/useTenantBranding', () => ({ useTenantBranding: branding }));
vi.mock('@/features/notifications/components/NotificationBell', () => ({
  NotificationBell: () => <button type="button">bell</button>,
}));
vi.mock('@/features/tenants/components/TenantContextBanner', () => ({
  TenantContextBanner: () => <div data-testid="banner" />,
}));
// The profile needs the whole app (sign-in, profile); a stand-in shows where the bar draws it.
vi.mock('@/features/spaces/components/ProfileButton', () => ({
  ProfileButton: () => <div data-testid="profile-button" />,
}));

import appShellSource from '@/shared/components/layout/AppShell.tsx?raw';
import { SpaceFrame } from '../components/SpaceFrame';
import { SpaceRoute } from '../components/SpaceRoute';
import { ShellFrame } from '../components/ShellFrame';
import { spaceRegistry } from '../registry';
import { resetSpaceLoads } from '../spaceLoads';

function renderAt(path: string, scopes: string[], frame: 'space' | 'shell' = 'space') {
  const user: MediaLakeUser = { userId: 'u1', tenantId: 't1', email: 'u@example.com', scopes };
  const root = createRootRoute({
    component: () => (
      <QueryClientProvider client={new QueryClient()}>
        <UserContext.Provider value={user}>
          {frame === 'space' ? <SpaceFrame /> : <ShellFrame />}
        </UserContext.Provider>
      </QueryClientProvider>
    ),
  });
  const space = createRoute({
    getParentRoute: () => root,
    path: '/s/$spaceId/$',
    component: function C() {
      const { spaceId, _splat } = space.useParams();
      return <SpaceRoute spaceId={spaceId} subpath={_splat ?? ''} registry={spaceRegistry} />;
    },
  });
  const other = createRoute({
    getParentRoute: () => root,
    path: '$',
    component: () => <p>page</p>,
  });
  const router = createRouter({
    routeTree: root.addChildren([space, other]),
    history: createMemoryHistory({ initialEntries: [path] }),
  });
  render(<RouterProvider router={router} />);
  return router;
}

beforeEach(() => {
  tenantList.data = [];
  resetSpaceLoads();
  get.mockReset();
  put.mockReset();
  put.mockResolvedValue({});
  branding.mockClear();
});

describe('/s/console/', () => {
  it('redirects to / for a user who can open Console', async () => {
    const router = renderAt('/s/console/', ['spaces.console:open']);
    await waitFor(() => expect(router.state.location.pathname).toBe('/'));
  });

  it('redirects any path below it to / too', async () => {
    const router = renderAt('/s/console/a/b', ['*:*']);
    await waitFor(() => expect(router.state.location.pathname).toBe('/'));
  });

  it('shows "no access" and stays put for a user who cannot open Console', async () => {
    const router = renderAt('/s/console/', ['spaces.agents:open']);
    expect(await screen.findByText('SPACES.NO_ACCESS_TITLE')).toBeInTheDocument();
    expect(router.state.location.pathname).toMatch(/^\/s\/console\/?$/);
  });
});

describe('the shell top bar', () => {
  it('has a Spaces button that opens /spaces', async () => {
    renderAt('/s/agents/', ['*:*']);
    const button = await screen.findByLabelText('SPACES.SPACES_BUTTON');
    expect(button).toHaveAttribute('href', '/spaces');
  });

  it('draws no Spaces button on the launcher: the brand links there (the mock-up has none)', async () => {
    renderAt('/spaces', ['*:*'], 'shell');
    await screen.findByTestId('shell-top-bar');
    expect(screen.queryByLabelText('SPACES.SPACES_BUTTON')).toBeNull();
    expect(screen.getByTestId('shell-logo')).toHaveAttribute('href', '/spaces');
  });

  it.each([
    ['a Space', '/s/agents/', 'space'],
    ['/me', '/me', 'shell'],
    ['/help', '/help', 'shell'],
    ['a chat', '/chat/abc', 'shell'],
  ] as const)('keeps the Spaces button beside the brand on %s', async (_n, path, frame) => {
    renderAt(path, ['*:*'], frame);
    const button = await screen.findByLabelText('SPACES.SPACES_BUTTON');
    const logo = screen.getByTestId('shell-logo');
    expect(logo.parentElement).toBe(button.parentElement);
  });

  it('is the only place the profile is drawn: the app shell no longer floats one', () => {
    expect(appShellSource).not.toMatch(/<ProfileButton/);
  });

  it.each([
    ['a Space', '/s/agents/', 'space'],
    ['the launcher', '/spaces', 'shell'],
    ['/me', '/me', 'shell'],
    ['/help', '/help', 'shell'],
    ['a chat', '/chat/abc', 'shell'],
  ] as const)(
    'draws the profile once, at the right end of the bar after Help and the bell, on %s',
    async (_n, path, frame) => {
      renderAt(path, ['*:*'], frame);
      const bar = await screen.findByTestId('shell-top-bar');
      const profiles = screen.getAllByTestId('profile-button');
      expect(profiles).toHaveLength(1);
      expect(bar).toContainElement(profiles[0]);
      const right = profiles[0].parentElement!;
      expect(right.lastElementChild).toBe(profiles[0]);
      expect(right.parentElement).toBe(bar);
      expect(bar.lastElementChild).toBe(right);
      const bell = screen.getByText('bell');
      const help = screen.getByRole('button', { name: 'HELP_PANEL.LAUNCHER' });
      expect(help.compareDocumentPosition(bell) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      expect(
        bell.compareDocumentPosition(profiles[0]) & Node.DOCUMENT_POSITION_FOLLOWING
      ).toBeTruthy();
    }
  );

  it('carries the tenant switcher and the bell, and applies tenant branding', async () => {
    tenantList.data = [{ tenantId: 't1' }, { tenantId: 't2' }];
    renderAt('/s/agents/', ['*:*']);
    expect(await screen.findByTestId('tenant-switcher')).toBeInTheDocument();
    expect(screen.getByText('bell')).toBeInTheDocument();
    expect(branding).toHaveBeenCalled();
  });
});

// Layout itself is measured in a browser (`03fix-logs/measure-shell-bar.mjs`); these pin the
// classes that make the bar give way, so a change of them is seen here.
describe('how the shell bar gives way on a narrow screen (classes, not layout)', () => {
  it('names the one tenant after the brand as "/ <name>", as the mock-up does, and hides it on a phone', async () => {
    tenantList.data = [{ tenantId: 't1' }];
    renderAt('/s/agents/', ['*:*']);
    await screen.findByTestId('shell-top-bar');
    const name = screen.getByTestId('shell-tenant-name');
    expect(name.textContent).toBe('/Example News');
    expect(name.className).toMatch(/(^|\s)hidden(\s|$)/);
    // From 1280px up: below that a Space's own controls in the centre slot need the room.
    expect(name.className).toMatch(/(^|\s)xl:flex(\s|$)/);
    expect(name.className).not.toMatch(/(^|\s)(md|lg):flex(\s|$)/);
    expect(screen.queryByTestId('tenant-switcher')).toBeNull();
    const logo = screen.getByTestId('shell-logo');
    expect(logo.compareDocumentPosition(name) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('names the active tenant the same way while the list loads or when it failed to load', async () => {
    (tenantList as { data: unknown }).data = undefined;
    renderAt('/s/agents/', ['*:*']);
    await screen.findByTestId('shell-top-bar');
    expect(screen.queryByTestId('tenant-switcher')).toBeNull();
    expect(screen.getByTestId('shell-tenant-name').textContent).toBe('/Example News');
  });

  it('asks the switcher for the mock-up look (look="bar"), for 2 tenants; the console keeps the default', async () => {
    tenantList.data = [{ tenantId: 't1' }, { tenantId: 't2' }];
    renderAt('/s/agents/', ['*:*']);
    const chip = await screen.findByTestId('tenant-switcher');
    expect(chip).toHaveAttribute('data-look', 'bar');
  });

  it('puts the switcher on the left, after the logo, for several tenants, with no second name', async () => {
    tenantList.data = [{ tenantId: 't1' }, { tenantId: 't2' }];
    renderAt('/s/agents/', ['*:*']);
    const chip = await screen.findByTestId('tenant-switcher');
    const logo = screen.getByTestId('shell-logo');
    expect(logo.compareDocumentPosition(chip) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.queryByTestId('shell-tenant-name')).toBeNull();
  });

  it('has the Media Lake logo as a named link to the launcher', async () => {
    renderAt('/s/agents/', ['*:*']);
    const logo = await screen.findByTestId('shell-logo');
    expect(logo).toHaveAttribute('href', '/spaces');
    expect(logo).toHaveAttribute('aria-label', 'SPACES.HOME_LINK');
    expect(logo.querySelector('svg')).not.toBeNull();
  });

  it('draws the brand as the mock-up does: the mark and the name side by side', async () => {
    renderAt('/s/agents/', ['*:*']);
    const logo = await screen.findByTestId('shell-logo');
    expect(logo.className).not.toMatch(/(^|\s)flex-col(\s|$)/);
    expect(logo.className).toMatch(/(^|\s)flex(\s|$)/);
    expect(logo.className).toMatch(/items-center/);
    expect(logo.className).not.toMatch(/w-\[70px\]/);
    expect(logo.querySelector('svg')!.getAttribute('class')).toMatch(/(^|\s)h-7 w-7(\s|$)/);
    const product = screen.getByTestId('shell-product-name');
    expect(product.textContent).toBe('APP.TITLE');
    expect(product.className).toMatch(/text-sm/);
    expect(product.className).toMatch(/font-semibold/);
    // One line only, so the brand cannot grow past the 48px bar.
    expect(product.className).toMatch(/(^|\s)truncate(\s|$)/);
    // On a phone only the mark shows, so a Space's controls in the centre slot keep their room.
    expect(product.className).toMatch(/(^|\s)hidden(\s|$)/);
    expect(product.className).toMatch(/sm:block/);
    expect(
      logo.compareDocumentPosition(product) & Node.DOCUMENT_POSITION_CONTAINED_BY
    ).toBeTruthy();
    // The mark comes before the name: it is left of it.
    expect(
      logo.querySelector('svg')!.compareDocumentPosition(product) & Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy();
  });

  it.each([
    ['a Space', '/s/agents/', 'space'],
    ['the launcher', '/spaces', 'shell'],
    ['a shell page', '/me', 'shell'],
  ] as const)('has no background, border or shadow on %s', async (_name, path, frame) => {
    renderAt(path, ['*:*'], frame);
    const bar = await screen.findByTestId('shell-top-bar');
    expect(bar.className).toMatch(/bg-transparent/);
    expect(bar.className).toMatch(/border-transparent/);
    expect(bar.className).not.toMatch(/surface-backdrop|--surface-bg|--surface-border|shadow/);
  });

  it('hides the tenant chip on a phone (the profile menu lists the tenants there)', async () => {
    tenantList.data = [{ tenantId: 't1' }, { tenantId: 't2' }];
    renderAt('/s/agents/', ['*:*']);
    const chip = await screen.findByTestId('tenant-switcher');
    expect(chip.parentElement!.className).toMatch(/(^|\s)hidden(\s|$)/);
    // From 1280px up, as the tenant name; below it the profile menu lists the tenants.
    expect(chip.parentElement!.className).toMatch(/(^|\s)xl:flex(\s|$)/);
    expect(chip.parentElement!.className).not.toMatch(/(^|\s)(md|lg):flex(\s|$)/);
  });

  it('makes the centre slot a box that clips sideways and shrinks', async () => {
    renderAt('/s/agents/', ['*:*']);
    await screen.findByTestId('shell-top-bar');
    const slot = document.querySelector('[data-slot="top-bar-centre"]')!;
    expect(slot.className).toMatch(/overflow-x-clip/);
    expect(slot.className).toMatch(/min-w-0/);
    expect(slot.className).toMatch(/flex-1/);
  });
});

describe('the height above the area, for panels fixed to the viewport', () => {
  it('publishes the bar and banner height as --shell-top, and removes it on leaving', async () => {
    const spy = vi
      .spyOn(HTMLElement.prototype, 'getBoundingClientRect')
      .mockReturnValue({ height: 95 } as DOMRect);
    renderAt('/s/agents/', ['*:*']);
    await screen.findByTestId('shell-top-bar');
    await waitFor(() =>
      expect(document.documentElement.style.getPropertyValue('--shell-top')).toBe('95px')
    );
    cleanup();
    expect(document.documentElement.style.getPropertyValue('--shell-top')).toBe('');
    spy.mockRestore();
  });
});

describe('the frames carry the bar and the banner once', () => {
  it.each(['space', 'shell'] as const)(
    '%s frame: one top bar, one banner, one main',
    async (frame) => {
      renderAt(frame === 'space' ? '/s/nope/' : '/me', ['*:*'], frame);
      await screen.findByTestId('shell-top-bar');
      expect(screen.getAllByTestId('shell-top-bar')).toHaveLength(1);
      expect(screen.getAllByTestId('banner')).toHaveLength(1);
      expect(document.querySelectorAll('#main-content')).toHaveLength(1);
    }
  );
});
