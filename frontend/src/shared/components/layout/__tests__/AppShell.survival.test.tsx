/**
 * AppShell — what lives in the shell must survive a change of child route.
 *
 * A chat run (ChatRuntimeMount) and an upload (UploadManagerProvider's single
 * Uppy) are owned by the shell. Switching the route rendered under the shell
 * must not remount them, or the run / upload would die on navigation.
 */
import { act, render, screen } from '@testing-library/react';
import {
  Outlet,
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
} from '@tanstack/react-router';
import { Component, useEffect, type ReactNode } from 'react';
import { describe, expect, it, vi } from 'vitest';

const mounts = vi.hoisted(() => ({ chat: 0, onboarding: 0, uppy: [] as object[] }));
const notif = vi.hoisted(() => ({ connectionState: 'connected', polling: vi.fn() }));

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
vi.mock('@/shared/components/effects/ThemeBackground', () => ({ ThemeBackground: () => null }));
vi.mock('@/shared/components/effects/FloatingOrbs', () => ({ FloatingOrbs: () => null }));
vi.mock('@/features/notifications/components/NotificationCenter', () => ({
  NotificationCenter: () => null,
}));
vi.mock('@/features/notifications/hooks/useWebSocketNotifications', () => ({
  NOTIFICATION_NAVIGATE_EVENT: 'notification-navigate',
  useWebSocketNotifications: () => ({ connectionState: notif.connectionState }),
}));
vi.mock('@/features/notifications/hooks/useNotificationPolling', () => ({
  useNotificationPolling: (options: unknown) => notif.polling(options),
}));
vi.mock('@/features/notifications/api', () => ({
  useNotificationPreferences: () => ({ data: undefined }),
}));
vi.mock('@/features/spaces/components/ProfileButton', () => ({ ProfileButton: () => null }));
// The recorder has its own tests; here it would need a query client the test does not build.
vi.mock('@/features/spaces/usePlaceRecorder', () => ({ usePlaceRecorder: () => {} }));
vi.mock('@/features/spaces/components/TenantSwitchLanding', () => ({
  TenantSwitchLanding: () => null,
}));
vi.mock('@/features/downloads/components/DownloadsHost', () => ({ DownloadsHost: () => null }));
vi.mock('@/features/downloads/hooks/useStartLinkedDownload', () => ({
  useStartLinkedDownload: () => vi.fn(),
}));
vi.mock('@/features/asset-bin', () => ({ useAssetBinActions: () => ({ showActivity: vi.fn() }) }));
vi.mock('@/stores/layoutStore', () => ({
  useLayoutActions: () => ({ closeAllSidebars: vi.fn() }),
}));
vi.mock('@/hooks/useKeyboard', () => ({ useKeyboard: () => {} }));
vi.mock('@/utils/performanceMonitor', () => ({
  usePerformanceMonitor: () => ({ startMonitoring: vi.fn(), stopMonitoring: vi.fn() }),
}));
vi.mock('@/features/auth', () => ({
  useAuth: () => ({ isAuthenticated: true, getAccessToken: vi.fn() }),
  useAuthUser: () => ({ id: 'u1', tenantId: 't1' }),
  useAuthSessionGeneration: () => 1,
}));
vi.mock('@/shared/api/mediaSession', () => ({ useMediaSession: () => {} }));
vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }));
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));
vi.mock('@/features/uploads/components/UploadTray', () => ({ UploadTray: () => null }));
vi.mock('@/features/uploads/hooks/useAssetUpload', () => {
  const uppy = {};
  return {
    useAssetUpload: () => {
      useEffect(() => {
        mounts.uppy.push(uppy);
      }, []);
      return {
        uppy,
        files: [],
        totalProgress: 0,
        isUploading: false,
        upload: () => Promise.resolve(),
        cancelAll: () => {},
        removeFile: () => {},
      };
    },
  };
});
vi.mock('@/features/chat/runtime/ChatRuntimeMount', () => ({
  ChatRuntimeMount: ({ children }: { children: React.ReactNode }) => {
    useEffect(() => {
      mounts.chat += 1;
    }, []);
    return <>{children}</>;
  },
}));
vi.mock('@/features/onboarding', () => ({
  OnboardingProvider: ({ children }: { children: React.ReactNode }) => {
    useEffect(() => {
      mounts.onboarding += 1;
    }, []);
    return <>{children}</>;
  },
}));

// The three frames AppLayout chooses between (Console's gate, the shell bar alone, a Space's),
// reduced to a marker and the outlet. The tests above do not render them.
const frames = vi.hoisted(() => ({ console: 0, space: 0, shell: 0 }));
vi.mock('@/features/spaces/components/ShellFrame', () => ({
  ShellFrame: () => {
    useEffect(() => {
      frames.shell += 1;
    }, []);
    return (
      <div data-testid="shell-frame">
        <Outlet />
      </div>
    );
  },
}));
vi.mock('@/features/spaces/components/ConsoleGate', () => ({
  ConsoleGate: () => {
    useEffect(() => {
      frames.console += 1;
    }, []);
    return (
      <div data-testid="console-frame">
        <Outlet />
      </div>
    );
  },
}));
vi.mock('@/features/spaces/components/SpaceFrame', () => ({
  SpaceFrame: () => {
    useEffect(() => {
      frames.space += 1;
    }, []);
    return (
      <div data-testid="space-frame">
        <Outlet />
      </div>
    );
  },
}));

import { AppShell } from '../AppShell';
// The Spaces side of the AppLayout switch, rendered directly (the switch's own test is
// AppLayout.switch.test.tsx).
import AppLayout from '../SpacesLayout';

describe('AppShell', () => {
  it('keeps the chat runtime, onboarding and the single uploader mounted across child routes', async () => {
    const root = createRootRoute({
      component: () => (
        <AppShell>
          <Outlet />
        </AppShell>
      ),
    });
    const a = createRoute({
      getParentRoute: () => root,
      path: '/a',
      component: () => <p>page a</p>,
    });
    const b = createRoute({
      getParentRoute: () => root,
      path: '/b',
      component: () => <p>page b</p>,
    });
    const router = createRouter({
      routeTree: root.addChildren([a, b]),
      history: createMemoryHistory({ initialEntries: ['/a'] }),
    });

    render(<RouterProvider router={router} />);
    await screen.findByText('page a');
    expect(mounts).toMatchObject({ chat: 1, onboarding: 1 });
    const firstUppy = mounts.uppy[0];

    await act(() => router.history.push('/b'));
    await screen.findByText('page b');
    await act(() => router.history.push('/a'));
    await screen.findByText('page a');

    expect(mounts.chat).toBe(1);
    expect(mounts.onboarding).toBe(1);
    expect(mounts.uppy).toEqual([firstUppy]);
  });

  it('lets an error inside the frame reach the boundary above the shell, as before the split', () => {
    class Boundary extends Component<{ children: ReactNode }, { failed: boolean }> {
      state = { failed: false };
      static getDerivedStateFromError() {
        return { failed: true };
      }
      render() {
        return this.state.failed ? <p>route error</p> : this.props.children;
      }
    }
    function Boom(): never {
      throw new Error('frame failed');
    }
    const spy = vi.spyOn(console, 'error').mockImplementation(() => {});
    render(
      <Boundary>
        <AppShell>
          <Boom />
        </AppShell>
      </Boundary>
    );
    expect(screen.getByText('route error')).toBeTruthy();
    spy.mockRestore();
  });

  it('polls for notifications only while the socket is not connected', () => {
    for (const [connectionState, enabled] of [
      ['connected', false],
      ['disconnected', true],
    ] as const) {
      notif.connectionState = connectionState;
      notif.polling.mockClear();
      const { unmount } = render(
        <AppShell>
          <p>child</p>
        </AppShell>
      );
      expect(notif.polling).toHaveBeenCalledWith(expect.objectContaining({ enabled }));
      unmount();
    }
    notif.connectionState = 'connected';
  });
});

describe('AppLayout frame swap (Spaces)', () => {
  it('swaps Console frame for the Space frame and back under one AppShell without remounting the chat runtime or the uploader', async () => {
    mounts.chat = 0;
    mounts.onboarding = 0;
    mounts.uppy.length = 0;
    frames.console = 0;
    frames.space = 0;
    frames.shell = 0;

    const root = createRootRoute({ component: AppLayout });
    const consolePage = createRoute({
      getParentRoute: () => root,
      path: '/search',
      component: () => <p>console page</p>,
    });
    const spacePage = createRoute({
      getParentRoute: () => root,
      path: '/s/$spaceId/$',
      component: () => <p>agents space</p>,
    });
    const shellPage = createRoute({
      getParentRoute: () => root,
      path: '/me',
      component: () => <p>profile page</p>,
    });
    const router = createRouter({
      routeTree: root.addChildren([consolePage, spacePage, shellPage]),
      history: createMemoryHistory({ initialEntries: ['/search'] }),
    });

    render(<RouterProvider router={router} />);
    await screen.findByText('console page');
    expect(screen.getByTestId('console-frame')).toBeTruthy();
    expect(mounts).toMatchObject({ chat: 1, onboarding: 1 });
    const firstUppy = mounts.uppy[0];

    await act(() => router.history.push('/s/agents/'));
    await screen.findByText('agents space');
    expect(screen.getByTestId('space-frame')).toBeTruthy();
    expect(screen.queryByTestId('console-frame')).toBeNull();

    await act(() => router.history.push('/me'));
    await screen.findByText('profile page');
    expect(screen.getByTestId('shell-frame')).toBeTruthy();

    await act(() => router.history.push('/search'));
    await screen.findByText('console page');

    // The frames did swap (each mounted afresh) ...
    expect(frames).toEqual({ console: 2, space: 1, shell: 1 });
    // ... and the shell's chat runtime, onboarding and single uploader did not.
    expect(mounts.chat).toBe(1);
    expect(mounts.onboarding).toBe(1);
    expect(mounts.uppy).toEqual([firstUppy]);
  });
});
