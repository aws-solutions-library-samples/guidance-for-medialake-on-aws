/**
 * The launcher, the entry check and the landing rule with the REAL registry of this build:
 * Agents, Console and the starter Space. Ticket 03's own tests use a fake registry; this file
 * checks what a user sees once the starter is one of the Spaces.
 */
import { render, screen, within, fireEvent } from '@testing-library/react';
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
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (k: string, o?: Record<string, unknown>) => (o?.count !== undefined ? `${k}:${o.count}` : k),
  }),
}));
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));
vi.mock('@/features/me', () => ({ useProfile: () => ({ data: { displayName: 'Ada Lovelace' } }) }));
vi.mock('@/features/chat', () => ({
  useChatSessions: () => [],
  useChatActions: () => ({ loadSessions: vi.fn() }),
}));

import { ApiError } from '@/shared/api';
import { Launcher } from '@/features/spaces/components/Launcher';
import { landingFor } from '@/features/spaces/landing';
import { openableSpaces } from '@/features/spaces/openable';
import { spaceRegistry } from '@/features/spaces/registry';

function renderLauncher(scopes: string[]) {
  const user: MediaLakeUser = { userId: 'u1', tenantId: 't1', email: 'u@example.com', scopes };
  const root = createRootRoute({
    component: () => (
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <UserContext.Provider value={user}>
          <Launcher />
        </UserContext.Provider>
      </QueryClientProvider>
    ),
  });
  const anywhere = createRoute({ getParentRoute: () => root, path: '$', component: () => null });
  const router = createRouter({
    routeTree: root.addChildren([anywhere]),
    history: createMemoryHistory({ initialEntries: ['/spaces'] }),
  });
  render(<RouterProvider router={router} />);
  return router;
}

beforeEach(() => {
  get.mockReset();
  put.mockReset();
  put.mockResolvedValue({});
  get.mockRejectedValue(
    new ApiError({ status: 404, error: { code: 'NOT_FOUND', message: 'x' } } as never)
  );
});

describe('the registry of this build', () => {
  it('holds Agents, Console, feed-triage, the library and the starter', () => {
    expect(spaceRegistry.ids()).toEqual(['agents', 'console', 'feed-triage', 'library', 'starter']);
  });
});

describe('the launcher with the starter Space in the build', () => {
  it('shows five tiles to a user who can open everything, the starter in its own colour', async () => {
    renderLauncher(['*:*']);
    expect(await screen.findByText('Starter')).toBeInTheDocument();
    expect(await screen.findByText('Agents')).toBeInTheDocument();
    expect(await screen.findByText('Console')).toBeInTheDocument();
    expect(screen.getByTestId('launcher-count')).toHaveTextContent('SPACES.SPACE_COUNT:5');
    const tile = screen.getByText('Starter').closest('button')!;
    expect(tile).toHaveAttribute('data-accent', 'teal');
    expect(within(tile).getByText('A tour of the SDK')).toBeInTheDocument();
  });

  it('draws the starter with its own icon, not the generic grid', async () => {
    renderLauncher(['spaces.starter:open']);
    const tile = (await screen.findByText('Starter')).closest('button')!;
    expect(tile.querySelector('svg.lucide-sparkles')).not.toBeNull();
    expect(tile.querySelector('svg.lucide-layout-grid')).toBeNull();
  });

  it('shows only the starter to a holder of its entry permission', async () => {
    renderLauncher(['spaces.starter:open']);
    expect(await screen.findByText('Starter')).toBeInTheDocument();
    expect(screen.queryByText('Console')).toBeNull();
    expect(screen.queryByText('Agents')).toBeNull();
    expect(screen.getByTestId('launcher-count')).toHaveTextContent('SPACES.SPACE_COUNT:1');
  });

  it("does not show the starter on another Space's entry permission", async () => {
    renderLauncher(['spaces.console:open', 'spaces.agents:open']);
    await screen.findByText('Console');
    expect(screen.queryByText('Starter')).toBeNull();
    expect(screen.getByTestId('launcher-count')).toHaveTextContent('SPACES.SPACE_COUNT:2');
  });

  it('opens the starter at /s/starter/ and remembers it', async () => {
    const router = renderLauncher(['*:*']);
    fireEvent.click((await screen.findByText('Starter')).closest('button')!);
    await vi.waitFor(() => expect(router.state.location.pathname).toMatch(/^\/s\/starter\/?$/));
    expect(put).toHaveBeenCalledWith('me/spaces/shell/prefs/last-space', { value: 'starter' });
  });
});

describe('the entry check and the landing rule with the real registry', () => {
  const ids = spaceRegistry.ids();

  it('Console stays closed to a holder of the starter permission only', () => {
    expect(openableSpaces(ids, ['spaces.starter:open'])).toEqual(['starter']);
  });

  it('a user whose only Space is the starter lands in it', () => {
    expect(landingFor(openableSpaces(ids, ['spaces.starter:open']))).toEqual({
      kind: 'space',
      spaceId: 'starter',
    });
  });

  it('a user with all five sees the launcher on first sign-in, then the last-used Space', () => {
    const all = openableSpaces(ids, ['*:*']);
    expect(all).toEqual(['agents', 'console', 'feed-triage', 'library', 'starter']);
    expect(landingFor(all, null)).toEqual({ kind: 'launcher' });
    expect(landingFor(all, 'starter')).toEqual({ kind: 'space', spaceId: 'starter' });
  });

  it('a user who can open nothing gets the empty result', () => {
    expect(landingFor(openableSpaces(ids, ['assets:read']))).toEqual({ kind: 'empty' });
  });
});
