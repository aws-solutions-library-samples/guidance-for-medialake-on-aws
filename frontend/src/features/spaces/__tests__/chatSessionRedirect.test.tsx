/**
 * `/chat/<id>` sends a user who can open Agents to the session in Agents; others keep the
 * full-page chat (R 13). The router here has no frame: which frame the page renders in is
 * ticket 03's (paths.ts), and this test must not depend on it.
 */
import { render, screen, waitFor } from '@testing-library/react';
import {
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
  Outlet,
} from '@tanstack/react-router';
import { describe, expect, it, vi } from 'vitest';
import { UserContext } from '@/authorization';
import type { MediaLakeUser } from '@/authorization';
import { createSpaceRegistry, type SpaceRegistry } from '../registry';

vi.mock('@/features/chat/components/ExpandedChatPage', () => ({
  ExpandedChatPage: ({ sessionId }: { sessionId: string }) => (
    <div data-testid="expanded-chat">{sessionId}</div>
  ),
}));

import { ChatSessionPage } from '../components/ChatSessionPage';

const registryWith = (ids: string[]): SpaceRegistry =>
  createSpaceRegistry(
    Object.fromEntries(
      ids.map((id) => [`/src/spaces/${id}/src/index.tsx`, async () => ({})])
    ) as never,
    Object.fromEntries(
      ids.map((id) => [`/src/spaces/${id}/space-manifest.json`, async () => ({ id })])
    ) as never
  );

function renderAt(path: string, scopes: string[], registry = registryWith(['agents'])) {
  const user: MediaLakeUser = { userId: 'u1', tenantId: 't1', email: 'u@example.com', scopes };
  const root = createRootRoute({
    component: () => (
      <UserContext.Provider value={user}>
        <Outlet />
      </UserContext.Provider>
    ),
  });
  const chat = createRoute({
    getParentRoute: () => root,
    path: '/chat/$sessionId',
    component: function Chat() {
      const { sessionId } = chat.useParams();
      return <ChatSessionPage sessionId={sessionId} registry={registry} />;
    },
  });
  const space = createRoute({
    getParentRoute: () => root,
    path: '/s/$spaceId/$',
    component: function Space() {
      const { spaceId, _splat } = space.useParams();
      return <div data-testid="space">{`${spaceId}|${_splat}`}</div>;
    },
  });
  const router = createRouter({
    routeTree: root.addChildren([chat, space]),
    history: createMemoryHistory({ initialEntries: [path] }),
  });
  render(<RouterProvider router={router} />);
  return router;
}

describe('/chat/<id>', () => {
  it.each([
    ['the exact entry permission', ['spaces.agents:open']],
    ['a wildcard over Spaces', ['spaces.*:open']],
    ['every permission', ['*:*']],
  ])('a user with %s lands on the session in Agents', async (_name, scopes) => {
    const router = renderAt('/chat/s-42', scopes);
    expect(await screen.findByTestId('space')).toHaveTextContent('agents|s-42');
    await waitFor(() => expect(router.state.location.pathname).toBe('/s/agents/s-42'));
    expect(screen.queryByTestId('expanded-chat')).toBeNull();
  });

  it.each([
    ['no Space permission', ['agents:read', 'agents:invoke']],
    ['another Space only', ['spaces.library:open']],
    ['no scopes', []],
  ])('a user with %s keeps the full-page chat', async (_name, scopes) => {
    const router = renderAt('/chat/s-42', scopes);
    expect(await screen.findByTestId('expanded-chat')).toHaveTextContent('s-42');
    expect(router.state.location.pathname).toBe('/chat/s-42');
  });

  it('keeps the full-page chat when Agents is not in this build', async () => {
    renderAt('/chat/s-42', ['spaces.agents:open'], registryWith([]));
    expect(await screen.findByTestId('expanded-chat')).toBeInTheDocument();
  });

  it.each([
    ['/chat/a%23b', 'a#b', '/s/agents/a%23b'],
    ['/chat/a%20b', 'a b', '/s/agents/a%20b'],
    ['/chat/x%25y', 'x%y', '/s/agents/x%25y'],
    ['/chat/sess_0f3a', 'sess_0f3a', '/s/agents/sess_0f3a'],
  ])('%s keeps the session id through the redirect (encoded once)', async (from, splat, to) => {
    const router = renderAt(from, ['spaces.agents:open']);
    expect(await screen.findByTestId('space')).toHaveTextContent(`agents|${splat}`);
    await waitFor(() => expect(router.state.location.href).toBe(to));
  });

  it('replaces the history entry, so Back does not bounce through /chat', async () => {
    const router = renderAt('/chat/s-1', ['spaces.agents:open']);
    await screen.findByTestId('space');
    expect(router.history.length).toBe(1);
  });

  // The route file renders this page only while the `spaces` flag is on, and loads it lazily
  // (so no Space code is requested with the flag off); with the flag off it renders main's
  // full-page chat. The behaviour is proven by routes/__tests__/spacesRouteGate.test.tsx; this
  // pins the file's shape.
  it('the route file renders this page lazily, behind the flag', async () => {
    const { readFileSync } = await import('node:fs');
    const { dirname, join } = await import('node:path');
    const { fileURLToPath } = await import('node:url');
    const here = dirname(fileURLToPath(import.meta.url));
    const source = readFileSync(join(here, '../../../routes/_layout/chat.$sessionId.tsx'), 'utf8');
    expect(source).toContain("import('@/features/spaces/components/ChatSessionPage')");
    expect(source).not.toMatch(/^import .* from '@\/features\/spaces\//m);
    expect(source).toContain("useLatchedReleaseFlag('spaces')");
    expect(source).toContain('<mod.ChatSessionPage sessionId={sessionId} />');
    expect(source).toContain('<ExpandedChatPage sessionId={sessionId} />');
  });
});
