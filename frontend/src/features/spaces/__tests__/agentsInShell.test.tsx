/**
 * Agents inside ticket 03's shell, with the real registry of this build (agents, console,
 * starter): `/chat/<id>` lands in Agents under the Space frame, and a user who cannot open
 * Agents keeps the full-page chat under the shell frame. The frame is chosen by 03's
 * `frameFor`, as `AppLayout` does.
 */
import { render, screen, waitFor, within } from '@testing-library/react';
import {
  Outlet,
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
  useLocation,
} from '@tanstack/react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { describe, expect, it, vi } from 'vitest';
import { UserContext } from '@/authorization';
import type { MediaLakeUser } from '@/authorization';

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
vi.mock('@/features/chat/store', () => ({
  useChatSessions: () => [{ id: 's1', title: 'Festival coverage' }],
  useActiveSessionId: () => 's1',
  useUnreadSessionIds: () => [],
  useChatActions: () => ({
    loadSessions: vi.fn(),
    selectSession: vi.fn(),
    closeChat: vi.fn(),
    deleteSession: vi.fn(),
  }),
}));
vi.mock('@/features/chat/hooks/useCanUseAssistant', () => ({ useCanUseAssistant: () => true }));
vi.mock('@/features/chat/hooks/useApplyUiAction', () => ({ useApplyUiAction: () => vi.fn() }));
vi.mock('@/features/chat/runtime/ChatAgentContext', () => ({
  useChatRuntimeStatus: () => ({ ready: true }),
}));
vi.mock('@/features/chat/runtime/ChatRuntimeProvider', () => ({
  ChatRuntimeBoundary: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
vi.mock('@/features/chat/runtime/AssistantChatView', () => ({
  AssistantChatView: () => <div data-testid="conversation">conversation</div>,
}));
vi.mock('@/spaces/agents/src/useThreadHistory', () => ({
  useThreadHistory: () => ({ history: [], ready: true }),
}));
vi.mock('@/features/chat/components/ExpandedChatPage', () => ({
  ExpandedChatPage: ({ sessionId }: { sessionId: string }) => (
    <div data-testid="expanded-chat">{sessionId}</div>
  ),
}));
const { get, put } = vi.hoisted(() => ({
  get: vi.fn(async () => ({ data: { items: [], pagination: { hasMore: false } } })),
  put: vi.fn(async () => ({ data: {} })),
}));
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, get, put, delete: vi.fn(), post: vi.fn() } };
});

import { SpaceFrame } from '../components/SpaceFrame';
import { ShellFrame } from '../components/ShellFrame';
import { SpaceRoute } from '../components/SpaceRoute';
import { ChatSessionPage } from '../components/ChatSessionPage';
import { frameFor } from '../paths';
import { spaceRegistry } from '../registry';

function Frame() {
  const frame = useLocation({ select: (l) => frameFor(l.pathname) });
  return frame === 'space' ? <SpaceFrame /> : frame === 'shell' ? <ShellFrame /> : <Outlet />;
}

function renderAt(path: string, scopes: string[]) {
  const user: MediaLakeUser = { userId: 'u1', tenantId: 't1', email: 'u@example.com', scopes };
  const root = createRootRoute({
    component: () => (
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <UserContext.Provider value={user}>
          <Frame />
        </UserContext.Provider>
      </QueryClientProvider>
    ),
  });
  const chat = createRoute({
    getParentRoute: () => root,
    path: '/chat/$sessionId',
    component: function Chat() {
      const { sessionId } = chat.useParams();
      return <ChatSessionPage sessionId={sessionId} />;
    },
  });
  const space = createRoute({
    getParentRoute: () => root,
    path: '/s/$spaceId/$',
    component: function Space() {
      const { spaceId, _splat } = space.useParams();
      return <SpaceRoute spaceId={spaceId} subpath={_splat ?? ''} />;
    },
  });
  const router = createRouter({
    routeTree: root.addChildren([chat, space]),
    history: createMemoryHistory({ initialEntries: [path] }),
  });
  render(<RouterProvider router={router} />);
  return router;
}

describe('Agents inside the shell, real registry', () => {
  it('the build registry holds agents, console, feed-triage, library and starter', () => {
    expect(spaceRegistry.ids()).toEqual(['agents', 'console', 'feed-triage', 'library', 'starter']);
  });

  it('/chat/<id> lands in Agents under the Space frame and the shell top bar', async () => {
    const router = renderAt('/chat/s1', ['spaces.agents:open', 'agents:read', 'agents:invoke']);
    await waitFor(() => expect(router.state.location.pathname).toBe('/s/agents/s1'));
    const nav = await screen.findByRole(
      'navigation',
      { name: 'chat:SESSIONS.TITLE' },
      { timeout: 15_000 }
    );
    expect(within(nav).getByRole('button', { name: /^Festival coverage/ })).toBeInTheDocument();
    expect(screen.getByTestId('conversation')).toBeInTheDocument();
    expect(screen.getByTestId('shell-top-bar')).toBeInTheDocument();
    expect(screen.queryByTestId('shell-frame')).toBeNull();
    expect(screen.queryByTestId('expanded-chat')).toBeNull();
  });

  it('a user who cannot open Agents keeps the full-page chat under the shell frame', async () => {
    const router = renderAt('/chat/s1', ['agents:read', 'agents:invoke']);
    expect(await screen.findByTestId('expanded-chat')).toHaveTextContent('s1');
    expect(router.state.location.pathname).toBe('/chat/s1');
    expect(screen.getByTestId('shell-frame')).toBeInTheDocument();
    expect(screen.getByTestId('shell-top-bar')).toBeInTheDocument();
  });
});
