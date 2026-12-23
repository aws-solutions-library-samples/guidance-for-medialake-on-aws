/**
 * The Space routes and `/chat/<id>` against the real route tree and the real flag plumbing
 * (`ReleaseFlagsProvider`, the gate, the latch), with the flag answer stubbed.
 *
 *   off: `/s/...`, `/spaces` and `/settings/spaces` are "Page not found"; none of their code is
 *        requested; `/chat/<id>` is main's chat page and does not redirect.
 *   on:  each draws its screen; `/chat/<id>` goes through the Spaces chat redirect.
 */
import { render, screen } from '@testing-library/react';
import { Outlet, RouterProvider, createMemoryHistory, createRouter } from '@tanstack/react-router';
import { InMemoryProvider } from '@openfeature/web-sdk';
import { OpenFeature } from '@openfeature/web-sdk';
import { afterEach, describe, expect, it, vi } from 'vitest';

// Some route modules read this at import time; jsdom has none.
vi.hoisted(() => {
  document.queryCommandSupported = () => false;
});
const answer = vi.hoisted(() => ({ spaces: false }));
const loaded = vi.hoisted(() => ({
  spaceRoute: vi.fn(),
  launcher: vi.fn(),
  assign: vi.fn(),
  chatSession: vi.fn(),
}));

vi.mock('@/features/release-flags/createProvider', () => ({
  createReleaseFlagsProvider: () =>
    new InMemoryProvider({
      spaces: {
        disabled: false,
        variants: { on: true, off: false },
        defaultVariant: answer.spaces ? 'on' : 'off',
      },
    }),
}));
vi.mock('@/features/auth/store/authStore', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/features/auth/store/authStore')>()),
  getAuthSession: () => ({ status: 'AUTHENTICATED' }),
}));
vi.mock('@/features/auth', () => ({ AuthStateWatcher: () => null }));
vi.mock('@tanstack/react-router-devtools', () => ({ TanStackRouterDevtools: () => null }));
// The layout and the tenant gate are not under test: a bare outlet stands for them.
vi.mock('@/features/config/components/TenantResolutionGate', () => ({
  TenantResolutionGate: () => <Outlet />,
}));
vi.mock('@/authorization', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/authorization')>()),
  RequirePermission: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
vi.mock('@/features/chat/components/ExpandedChatPage', () => ({
  ExpandedChatPage: ({ sessionId }: { sessionId: string }) => (
    <div data-testid="expanded-chat">{sessionId}</div>
  ),
}));
vi.mock('@/features/spaces/components/SpaceRoute', () => {
  loaded.spaceRoute();
  return { SpaceRoute: () => <div data-testid="space-route" /> };
});
vi.mock('@/features/spaces/components/Launcher', () => {
  loaded.launcher();
  return { Launcher: () => <div data-testid="launcher" /> };
});
vi.mock('@/features/settings/permissions/components/SpaceAssignScreen', () => {
  loaded.assign();
  return { SpaceAssignScreen: () => <div data-testid="assign-screen" /> };
});
vi.mock('@/features/spaces/components/ChatSessionPage', () => {
  loaded.chatSession();
  return { ChatSessionPage: () => <div data-testid="chat-session-page" /> };
});

import { routeTree } from '@/routeTree.gen';
import { queryClient } from '@/lib/queryClient';

async function renderAt(path: string, spaces: boolean) {
  answer.spaces = spaces;
  const router = createRouter({
    routeTree,
    context: { queryClient },
    history: createMemoryHistory({ initialEntries: [path] }),
  });
  render(<RouterProvider router={router} />);
  return router;
}

afterEach(async () => {
  Object.values(loaded).forEach((spy) => spy.mockClear());
  await OpenFeature.clearProviders();
});

const notFound = () => screen.findByRole('heading', { name: /page not found/i });

describe('flag off', () => {
  it.each(['/s/library/x', '/s/agents/', '/spaces', '/settings/spaces'])(
    '%s is "Page not found" and requests no Space code',
    async (path) => {
      await renderAt(path, false);
      expect(await notFound()).toBeInTheDocument();
      for (const [name, spy] of Object.entries(loaded)) {
        expect(spy, name).not.toHaveBeenCalled();
      }
    }
  );

  it("/chat/<id> is main's chat page, with no redirect", async () => {
    const router = await renderAt('/chat/abc', false);
    expect(await screen.findByTestId('expanded-chat')).toHaveTextContent('abc');
    expect(router.state.location.pathname).toBe('/chat/abc');
    expect(loaded.chatSession).not.toHaveBeenCalled();
  });
});

describe('flag on', () => {
  it.each([
    ['/s/library/x', 'space-route', 'spaceRoute'],
    ['/spaces', 'launcher', 'launcher'],
    ['/settings/spaces', 'assign-screen', 'assign'],
    ['/chat/abc', 'chat-session-page', 'chatSession'],
  ] as const)('%s draws its screen', async (path, testId, spy) => {
    await renderAt(path, true);
    expect(await screen.findByTestId(testId)).toBeInTheDocument();
    expect(loaded[spy]).toHaveBeenCalled();
    expect(screen.queryByTestId('expanded-chat')).toBeNull();
  });
});
