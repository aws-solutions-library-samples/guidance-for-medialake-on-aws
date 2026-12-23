/**
 * The console layout (the `spaces` flag's off side) mounts main's floating "?" once, besides the
 * menu, the top bar and the page. Main's OnboardingProvider mounted it; the Spaces provider does
 * not, so the console layout must (BD2).
 */
import { render, screen } from '@testing-library/react';
import {
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
} from '@tanstack/react-router';
import type { ReactNode } from 'react';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }));
vi.mock('@/stores/themeStore', () => ({
  useActiveThemeId: () => 'default',
  useIsGlass: () => false,
}));
vi.mock('@/features/theme-management/hooks/useThemeShortcuts', () => ({
  useThemeShortcuts: () => {},
}));
vi.mock('@/features/theme-management/hooks/useThemeRuntime', () => ({ useThemeRuntime: () => {} }));
vi.mock('@/features/me/hooks/useLanguagePreference', () => ({ useLanguageSync: () => {} }));
vi.mock('@/features/me/hooks/useTimeZonePreference', () => ({ useTimeZoneSync: () => {} }));
vi.mock('../ConsoleTopBar', () => ({ ConsoleTopBar: () => <header data-testid="top-bar" /> }));
vi.mock('../ConsoleLeftMenuSidebar', () => ({
  ConsoleLeftMenuSidebar: () => <nav data-testid="left-menu" />,
}));
vi.mock('@/shared/components/ui/CommandPalette', () => ({ CommandPalette: () => null }));
vi.mock('@/shared/components/effects/ThemeBackground', () => ({ ThemeBackground: () => null }));
vi.mock('@/shared/components/effects/FloatingOrbs', () => ({ FloatingOrbs: () => null }));
vi.mock('@/features/uploads', () => ({
  UploadModal: () => null,
  UploadTray: () => null,
  UploadManagerProvider: ({ children }: { children: ReactNode }) => <>{children}</>,
  useUploadModalControls: () => ({ isModalOpen: false, openModal: vi.fn(), closeModal: vi.fn() }),
}));
vi.mock('@/features/chat', () => ({
  ChatPanel: () => null,
  useChatActions: () => ({ toggleChat: vi.fn() }),
}));
vi.mock('@/features/chat/runtime/ChatRuntimeMount', () => ({
  ChatRuntimeMount: ({ children }: { children: ReactNode }) => <>{children}</>,
}));
vi.mock('@/features/chat/hooks/useCanUseAssistant', () => ({ useCanUseAssistant: () => false }));
vi.mock('@/features/chat/dock', () => ({
  AgentPromptDock: () => null,
  AgentPromptDockSpacer: () => null,
  AgentPromptShortcut: () => null,
}));
vi.mock('@/features/downloads/components/DownloadsHost', () => ({ DownloadsHost: () => null }));
vi.mock('@/features/downloads/hooks/useActivityDeepLink', () => ({
  activityJobFromUrl: () => null,
  downloadJobFromUrl: () => null,
}));
vi.mock('@/features/downloads/hooks/useStartLinkedDownload', () => ({
  useStartLinkedDownload: () => vi.fn(),
}));
vi.mock('@/features/downloads/utils/activity', () => ({ useActiveDownloadCount: () => 0 }));
vi.mock('@/features/asset-bin', () => ({
  AssetBinAgentTools: () => null,
  AssetBinPanel: () => null,
  useAssetBinCount: () => 0,
  useAssetBinActions: () => ({ toggleBin: vi.fn(), showActivity: vi.fn() }),
  useAssetBinIsOpen: () => false,
  useAssetBinPanelWidth: () => 0,
}));
vi.mock('@/features/notifications/components/NotificationCenter', () => ({
  NotificationCenter: () => null,
}));
vi.mock('@/features/notifications/hooks/useWebSocketNotifications', () => ({
  NOTIFICATION_NAVIGATE_EVENT: 'x-navigate',
  useWebSocketNotifications: () => ({ connectionState: 'connected' }),
}));
vi.mock('@/features/notifications/hooks/useNotificationPolling', () => ({
  useNotificationPolling: () => {},
}));
vi.mock('@/features/notifications/api', () => ({
  useNotificationPreferences: () => ({ data: undefined }),
}));
vi.mock('@/features/tenants/components/TenantContextBanner', () => ({
  TenantContextBanner: () => null,
}));
vi.mock('@/stores/layoutStore', () => ({
  useLeftMenuSidebarWidth: () => 72,
  useIsLeftSidebarOpen: () => false,
  useLeftSidebarWidth: () => 0,
  useLayoutActions: () => ({ closeAllSidebars: vi.fn() }),
}));
vi.mock('@/hooks/useKeyboard', () => ({ useKeyboard: () => {} }));
vi.mock('@/hooks/useCommandPalette', () => ({
  useCommandPalette: () => ({ isOpen: false, close: vi.fn() }),
}));
vi.mock('@/utils/performanceMonitor', () => ({
  usePerformanceMonitor: () => ({ startMonitoring: vi.fn(), stopMonitoring: vi.fn() }),
}));
vi.mock('@/features/auth', () => ({
  useAuth: () => ({ signOut: vi.fn(), isAuthenticated: true, getAccessToken: vi.fn() }),
  useAuthUser: () => ({ id: 'u1', tenantId: 't1' }),
  useAuthSessionGeneration: () => 1,
}));
// The onboarding surfaces (tour runner, help panel) are not under test.
vi.mock('@/features/onboarding', () => ({
  OnboardingProvider: ({ children }: { children: ReactNode }) => <>{children}</>,
}));
vi.mock('@/shared/api/mediaSession', () => ({ useMediaSession: () => {} }));
vi.mock('@/authorization', () => ({
  usePermission: () => ({ can: () => false, isAuthenticated: true }),
}));
vi.mock('@/features/entities/api', () => ({
  useEntityFacets: () => ({}),
  useEntityTypes: () => ({}),
}));

import { ConsoleLayout } from '../ConsoleLayout';

function renderLayout() {
  const root = createRootRoute({ component: ConsoleLayout });
  const page = createRoute({
    getParentRoute: () => root,
    path: '/',
    component: () => <p>the page</p>,
  });
  const router = createRouter({
    routeTree: root.addChildren([page]),
    history: createMemoryHistory({ initialEntries: ['/'] }),
  });
  render(<RouterProvider router={router} />);
}

describe('ConsoleLayout', () => {
  it('draws the menu, the top bar, the page and one floating "?"', async () => {
    renderLayout();
    expect(await screen.findByText('the page')).toBeInTheDocument();
    expect(screen.getByTestId('left-menu')).toBeInTheDocument();
    expect(screen.getByTestId('top-bar')).toBeInTheDocument();
    expect(document.querySelectorAll('[data-onboarding="help-launcher"]')).toHaveLength(1);
  });
});
