/**
 * AppLayout picks the frame by path: the Space frame under `/s/`, the shell bar alone for the root
 * pages every signed-in user may open (`/spaces`, `/me`, `/help`, `/chat/<id>`, ...), and Console's
 * gate for `/` and every other route.
 */
import { render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import {
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
} from '@tanstack/react-router';
import type { ReactNode } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/shared/components/layout/AppShell', () => ({
  AppShell: ({ children }: { children: ReactNode }) => <div data-testid="shell">{children}</div>,
}));
vi.mock('@/features/spaces/components/ConsoleGate', () => ({
  ConsoleGate: () => <div data-testid="console-frame" />,
}));
vi.mock('@/features/spaces/components/ShellFrame', () => ({
  ShellFrame: () => <div data-testid="shell-frame" />,
}));
vi.mock('@/features/spaces/components/SpaceFrame', () => ({
  SpaceFrame: () => <div data-testid="space-frame" />,
}));

import { AppLayout } from '@/shared/components/layout/AppLayout';
import { clearSpacesFlag, setSpacesFlag, WithSpacesFlag } from '@/test/spacesFlag';

// These frames are the `spaces` flag's on side.
beforeEach(() => setSpacesFlag(true));
afterEach(clearSpacesFlag);

function renderAt(path: string) {
  // The layout runs the place recorder, which reads the query client.
  const client = new QueryClient();
  const root = createRootRoute({
    component: () => (
      <WithSpacesFlag>
        <QueryClientProvider client={client}>
          <AppLayout />
        </QueryClientProvider>
      </WithSpacesFlag>
    ),
  });
  const any = createRoute({ getParentRoute: () => root, path: '$', component: () => null });
  const router = createRouter({
    routeTree: root.addChildren([any]),
    history: createMemoryHistory({ initialEntries: [path] }),
  });
  render(<RouterProvider router={router} />);
}

describe('AppLayout frame selection', () => {
  it.each(['/', '/search', '/assets/abc', '/settings/users', '/sx', '/chat', '/chat/a/b', '/mex'])(
    "%s renders in Console's frame",
    async (path) => {
      renderAt(path);
      expect(await screen.findByTestId('console-frame')).toBeInTheDocument();
      expect(screen.queryByTestId('space-frame')).toBeNull();
      expect(screen.queryByTestId('shell-frame')).toBeNull();
    }
  );

  // The open root pages (requirement 6a) render under the shell bar alone.
  it.each([
    '/spaces',
    '/spaces/',
    '/me',
    '/me/agents',
    '/chat/abc',
    '/help',
    '/help/setup',
    '/interrupts/abc',
    '/oauth/callback',
    '/integrations/oauth/callback',
    '/Me',
    '/SPACES',
  ])('%s renders under the shell bar alone', async (path) => {
    renderAt(path);
    expect(await screen.findByTestId('shell-frame')).toBeInTheDocument();
    expect(screen.queryByTestId('console-frame')).toBeNull();
    expect(screen.queryByTestId('space-frame')).toBeNull();
  });

  it.each([
    '/s',
    '/s/',
    '/s/agents',
    '/s/agents/',
    '/s/agents/a/b',
    '/s/nope/',
    '/S/agents/',
    '/S/agents',
  ])('%s renders in the Space frame', async (path) => {
    renderAt(path);
    expect(await screen.findByTestId('space-frame')).toBeInTheDocument();
    expect(screen.queryByTestId('console-frame')).toBeNull();
    expect(screen.queryByTestId('shell-frame')).toBeNull();
  });
});
