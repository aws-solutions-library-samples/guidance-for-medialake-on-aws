import { useEffect, useMemo, useRef, type ReactNode } from 'react';
import { useNavigate } from '@tanstack/react-router';
import { clsx } from 'clsx';
import { useActiveThemeId, useIsGlass } from '@/stores/themeStore';
import { useThemeShortcuts } from '@/features/theme-management/hooks/useThemeShortcuts';
import { useThemeRuntime } from '@/features/theme-management/hooks/useThemeRuntime';
import { useLanguageSync } from '@/features/me/hooks/useLanguagePreference';
import { useTimeZoneSync } from '@/features/me/hooks/useTimeZonePreference';
import { ThemeBackground } from '@/shared/components/effects/ThemeBackground';
import { FloatingOrbs } from '@/shared/components/effects/FloatingOrbs';
import { UploadTray, UploadManagerProvider } from '@/features/uploads';
import { ChatRuntimeMount } from '@/features/chat/runtime/ChatRuntimeMount';
import { DownloadsHost } from '@/features/downloads/components/DownloadsHost';
import {
  activityJobFromUrl,
  downloadJobFromUrl,
} from '@/features/downloads/hooks/useActivityDeepLink';
import { useStartLinkedDownload } from '@/features/downloads/hooks/useStartLinkedDownload';
import { useAssetBinActions } from '@/features/asset-bin';
import { NotificationCenter } from '@/features/notifications/components/NotificationCenter';
import {
  NOTIFICATION_NAVIGATE_EVENT,
  useWebSocketNotifications,
} from '@/features/notifications/hooks/useWebSocketNotifications';
import { useNotificationPolling } from '@/features/notifications/hooks/useNotificationPolling';
import { useNotificationPreferences } from '@/features/notifications/api';
import { useLayoutActions } from '@/stores/layoutStore';
import { useKeyboard } from '@/hooks/useKeyboard';
import { usePerformanceMonitor } from '@/utils/performanceMonitor';
import { useAuth, useAuthSessionGeneration, useAuthUser } from '@/features/auth';
import { OnboardingProvider } from '@/features/onboarding';
import { useMediaSession } from '@/shared/api/mediaSession';
import { useI18n } from '@/i18n';
import { TenantSwitchLanding } from '@/features/spaces/components/TenantSwitchLanding';

/**
 * The shell: everything that must outlive a change of route (and, later, of Space).
 *
 * It owns the single Uppy uploader, the chat run lifecycle, onboarding with its
 * help launcher, downloads, notifications, and the theme / language / time-zone
 * hooks. `children` is the screen frame (today Console's `ConsoleFrame`); it is
 * rendered inside the shell's flex container, so swapping or re-rendering it
 * never remounts anything here.
 */
export function AppShell({ children }: { children: ReactNode }) {
  // The upload manager provider must wrap everything that consumes it (the
  // inner shell, the frame's modal, and the tray), and it must live at THIS
  // level so the single Uppy instance survives route navigation.
  return (
    <UploadManagerProvider>
      <AppShellInner>{children}</AppShellInner>
    </UploadManagerProvider>
  );
}

function AppShellInner({ children }: { children: ReactNode }) {
  const { t } = useI18n('common');
  const themeName = useActiveThemeId();
  const isGlass = useIsGlass();
  useThemeShortcuts();
  // Backend prefs pull, org policy + admin theme load, active-theme
  // validation, and ThemeUpdated WebSocket subscription.
  useThemeRuntime();
  // Apply the signed-in user's saved language (see useLanguagePreference).
  useLanguageSync();
  useTimeZoneSync();
  const { startMonitoring, stopMonitoring } = usePerformanceMonitor();
  const { isAuthenticated, getAccessToken } = useAuth();
  const navigate = useNavigate();
  const authUser = useAuthUser();
  const authSessionGeneration = useAuthSessionGeneration();
  const { data: notificationPreferences } = useNotificationPreferences();
  const { showActivity } = useAssetBinActions();
  const startLinkedDownload = useStartLinkedDownload();
  const { closeAllSidebars } = useLayoutActions();

  const toastPreferences = useMemo(
    () =>
      notificationPreferences
        ? {
            toastEnabled: notificationPreferences.toastEnabled,
            toastDisabledTypes: notificationPreferences.toastDisabledTypes,
          }
        : undefined,
    [notificationPreferences]
  );

  // Initialize WebSocket notifications. Passing userId subscribes the socket to
  // the per-user notifications channel; toast preferences gate popups.
  const { connectionState } = useWebSocketNotifications({
    isAuthenticated,
    getAccessToken,
    userId: authUser?.id,
    tenantId: authUser?.tenantId,
    sessionGeneration: authSessionGeneration,
    toastPreferences,
  });

  // No socket (a private deployment has no WebSocket endpoint the browser can
  // reach, and a public one can lose it): read notifications by polling instead,
  // so toasts, the bell and "your job finished" still happen.
  useNotificationPolling({
    enabled: isAuthenticated && connectionState !== 'connected',
    toastPreferences,
  });

  // Media-session cookies: authorize all unsigned /media/* reads (thumbnails,
  // hover proxies, DZI tiles). Tenant-scoped — re-mints on tenant switch.
  useMediaSession({
    enabled: isAuthenticated,
    tenantId: authUser?.tenantId,
    userId: authUser?.id,
  });

  // Global keyboard shortcuts
  useKeyboard({
    onEscape: closeAllSidebars,
  });

  // Start performance monitoring on mount, stop on unmount
  useEffect(() => {
    startMonitoring();
    return () => stopMonitoring();
  }, [startMonitoring, stopMonitoring]);

  // Handle notification navigation, staying on the page for downloads:
  // * `?download={job}` (a ready download's Download action; also older `/me?download=`
  //   links) starts the download now, or opens Activity when it is not ready;
  // * `?activity={job}` opens the Bin panel's Activity side on that job.
  const handleNotificationNavigate = (url: string) => {
    const downloadJob = downloadJobFromUrl(url);
    if (downloadJob) {
      void startLinkedDownload(downloadJob);
      return;
    }
    const activityJob = activityJobFromUrl(url);
    if (activityJob) {
      showActivity(activityJob);
      return;
    }
    navigate({ to: url });
  };
  // Toast actions on live notifications route through the same handler.
  const navigateRef = useRef(handleNotificationNavigate);
  useEffect(() => {
    navigateRef.current = handleNotificationNavigate;
  });
  useEffect(() => {
    const onNavigate = (event: Event) => {
      const url = (event as CustomEvent<{ url?: string }>).detail?.url;
      if (url) navigateRef.current(url);
    };
    window.addEventListener(NOTIFICATION_NAVIGATE_EVENT, onNavigate);
    return () => window.removeEventListener(NOTIFICATION_NAVIGATE_EVENT, onNavigate);
  }, []);

  return (
    <OnboardingProvider>
      {/* Owns the agent run lifecycle above the panel and the router outlet, so a
          run survives closing the chat, switching views, and route changes. */}
      <ChatRuntimeMount>
        <div
          className={clsx(
            'relative min-h-screen flex transition-all duration-1000 overflow-x-hidden',
            // Theme token, not raw palette - the animated background renders on top
            'bg-background'
          )}
        >
          {/* Dynamic Background Based on Theme */}
          <ThemeBackground />
          {themeName === 'aurora' && isGlass && <FloatingOrbs />}

          {/* First keyboard stop: bypass persistent navigation and global actions. */}
          <a
            href="#main-content"
            className={clsx(
              'fixed left-4 top-3 z-[100] -translate-y-20 rounded-md bg-surface-raised-bg px-3 py-2',
              'text-sm font-semibold text-text shadow-lg transition-transform focus:translate-y-0',
              'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
            )}
          >
            {t('ACCESSIBILITY.SKIP_TO_CONTENT')}
          </a>

          {children}

          {/* Notification Center Panel */}
          <NotificationCenter onNavigate={handleNotificationNavigate} />

          {/* Downloads: restore dialog, progress tray, notification refresh. */}
          <DownloadsHost />

          {/* Persistent upload tray (click-away progress surface) */}
          <UploadTray />

          {/* After a tenant switch: the landing rule again, the open Space back at its root. */}
          <TenantSwitchLanding />
        </div>
      </ChatRuntimeMount>
    </OnboardingProvider>
  );
}
