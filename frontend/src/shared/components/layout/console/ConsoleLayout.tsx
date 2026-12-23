import { Outlet, useNavigate } from '@tanstack/react-router';
import { useActiveThemeId, useIsGlass } from '@/stores/themeStore';
import { useThemeShortcuts } from '@/features/theme-management/hooks/useThemeShortcuts';
import { useThemeRuntime } from '@/features/theme-management/hooks/useThemeRuntime';
import { useLanguageSync } from '@/features/me/hooks/useLanguagePreference';
import { useTimeZoneSync } from '@/features/me/hooks/useTimeZonePreference';
import { ConsoleTopBar } from './ConsoleTopBar';
import { ConsoleLeftMenuSidebar } from './ConsoleLeftMenuSidebar';
import { FloatingHelpLauncher } from './FloatingHelpLauncher';
import { CommandPalette } from '@/shared/components/ui/CommandPalette';
import { ThemeBackground } from '@/shared/components/effects/ThemeBackground';
import { FloatingOrbs } from '@/shared/components/effects/FloatingOrbs';
import {
  UploadModal,
  UploadTray,
  UploadManagerProvider,
  useUploadModalControls,
} from '@/features/uploads';
import { ChatPanel, useChatActions } from '@/features/chat';
import { ChatRuntimeMount } from '@/features/chat/runtime/ChatRuntimeMount';
import { useCanUseAssistant } from '@/features/chat/hooks/useCanUseAssistant';
import { AgentPromptDock, AgentPromptDockSpacer, AgentPromptShortcut } from '@/features/chat/dock';
import { DownloadsHost } from '@/features/downloads/components/DownloadsHost';
import {
  activityJobFromUrl,
  downloadJobFromUrl,
} from '@/features/downloads/hooks/useActivityDeepLink';
import { useStartLinkedDownload } from '@/features/downloads/hooks/useStartLinkedDownload';
import { useActiveDownloadCount } from '@/features/downloads/utils/activity';
import {
  AssetBinAgentTools,
  AssetBinPanel,
  useAssetBinCount,
  useAssetBinActions,
  useAssetBinIsOpen,
  useAssetBinPanelWidth,
} from '@/features/asset-bin';
import { NotificationCenter } from '@/features/notifications/components/NotificationCenter';
import {
  NOTIFICATION_NAVIGATE_EVENT,
  useWebSocketNotifications,
} from '@/features/notifications/hooks/useWebSocketNotifications';
import { useNotificationPolling } from '@/features/notifications/hooks/useNotificationPolling';
import { useNotificationPreferences } from '@/features/notifications/api';
import { TenantContextBanner } from '@/features/tenants/components/TenantContextBanner';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import {
  useLeftMenuSidebarWidth,
  useIsLeftSidebarOpen,
  useLeftSidebarWidth,
  useLayoutActions,
} from '@/stores/layoutStore';
import { useKeyboard } from '@/hooks/useKeyboard';
import { useCommandPalette } from '@/hooks/useCommandPalette';
import { usePerformanceMonitor } from '@/utils/performanceMonitor';
import { useAuth } from '@/features/auth';
import { OnboardingProvider } from '@/features/onboarding';
import { useEffect, useMemo, useRef, useState } from 'react';
import { AppScrollProvider } from '@/shared/components/layout/AppScrollContext';
import { useMediaSession } from '@/shared/api/mediaSession';
import { useAuthSessionGeneration, useAuthUser } from '@/features/auth';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { usePermission } from '@/authorization';
// Leaf module, not the entities barrel: AppLayout is shell code mounted on
// every page, and the barrel would drag the whole entities UI (view renderer,
// MapLibre) into the entry chunk — see routes/__tests__/eagerImportBoundary.
import { useEntityFacets, useEntityTypes } from '@/features/entities/api';

function EntityCatalogPrefetch() {
  const authUser = useAuthUser();
  const { can, isAuthenticated } = usePermission();
  const tenantId = authUser?.tenantId ?? '';
  const enabled = isAuthenticated && tenantId !== '' && can('read', 'Entity');

  useEntityTypes({ tenantId, enabled });
  useEntityFacets({ tenantId, enabled });
  return null;
}

export function ConsoleLayout() {
  // The upload manager provider must wrap everything that consumes it (the
  // inner layout, the modal, and the tray), and it must live at THIS level so
  // the single Uppy instance survives route navigation inside the layout.
  return (
    <UploadManagerProvider>
      <ConsoleLayoutInner />
    </UploadManagerProvider>
  );
}

function ConsoleLayoutInner() {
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
  const canUseAssistant = useCanUseAssistant();
  const { startMonitoring, stopMonitoring } = usePerformanceMonitor();
  const { signOut, isAuthenticated, getAccessToken } = useAuth();
  const navigate = useNavigate();
  const authUserForWs = useAuthUser();
  const authSessionGeneration = useAuthSessionGeneration();
  const { data: notificationPreferences } = useNotificationPreferences();

  // The <main> scroll container — exposed via AppScrollContext so
  // virtualized grids can target it (with scrollMargin).
  const [scrollElement, setScrollElement] = useState<HTMLElement | null>(null);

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
    userId: authUserForWs?.id,
    tenantId: authUserForWs?.tenantId,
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
  const authUser = useAuthUser();
  useMediaSession({
    enabled: isAuthenticated,
    tenantId: authUser?.tenantId,
    userId: authUser?.id,
  });

  // Zustand store - state selectors (atomic)
  const leftMenuSidebarWidth = useLeftMenuSidebarWidth();
  const isLeftSidebarOpen = useIsLeftSidebarOpen();
  const leftSidebarWidth = useLeftSidebarWidth();

  // Zustand store - actions (single stable reference)
  const { closeAllSidebars } = useLayoutActions();

  // Asset Bin store
  const binCount = useAssetBinCount();
  const isBinOpen = useAssetBinIsOpen();
  const binPanelWidth = useAssetBinPanelWidth();
  const { toggleBin, showActivity } = useAssetBinActions();
  const activeDownloads = useActiveDownloadCount();
  const startLinkedDownload = useStartLinkedDownload();

  // Chat store
  const { toggleChat } = useChatActions();

  // Command Palette with Cmd+K / Ctrl+K shortcut
  const { isOpen: isCommandPaletteOpen, close: closeCommandPalette } = useCommandPalette();

  // Global keyboard shortcuts
  useKeyboard({
    onEscape: closeAllSidebars,
  });

  // Start performance monitoring on mount, stop on unmount
  useEffect(() => {
    startMonitoring();
    return () => stopMonitoring();
  }, [startMonitoring, stopMonitoring]);

  // Upload modal state lives in the app-wide upload manager (provider wraps
  // this layout below) so in-flight batches survive modal close + navigation.
  const { isModalOpen: isUploadModalOpen, openModal, closeModal } = useUploadModalControls();

  const handleUpload = () => {
    openModal();
  };

  const handleChatClick = () => {
    toggleChat();
  };

  const handleBinClick = () => {
    toggleBin();
  };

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

  const handleSignOut = async () => {
    await signOut();
    navigate({ to: '/login' });
  };

  // Calculate main content margins based on sidebar + bin panel states.
  // The open bin RESERVES space (margin-right) instead of overlaying, so
  // page content (asset cards) reflows left and is never hidden under it.
  const mainContentMargin = useMemo(() => {
    let leftMargin = leftMenuSidebarWidth;

    if (isLeftSidebarOpen) {
      leftMargin += leftSidebarWidth + 10; // Add sidebar width + gap
    }

    // Panel is fixed at right-[10px]; +10 more for a matching gap.
    const rightMargin = isBinOpen ? binPanelWidth + 20 : 0;

    return {
      marginLeft: `${leftMargin}px`,
      marginRight: `${rightMargin}px`,
      transition: 'margin-left 0.3s ease-out, margin-right 0.3s ease-out',
    };
  }, [leftMenuSidebarWidth, isLeftSidebarOpen, leftSidebarWidth, isBinOpen, binPanelWidth]);

  // Render background based on current theme using unified ThemeBackground
  const renderBackground = () => (
    <>
      <ThemeBackground />
      {themeName === 'aurora' && isGlass && <FloatingOrbs />}
    </>
  );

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
          {renderBackground()}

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

          {/* Left Menu Icon Sidebar */}
          <ConsoleLeftMenuSidebar onSignOutClick={handleSignOut} />

          {/* Top Bar */}
          <ConsoleTopBar
            onUploadClick={handleUpload}
            onChatClick={handleChatClick}
            onBinClick={handleBinClick}
            binCount={binCount}
            activeJobCount={activeDownloads}
          />

          {/* Notification Center Panel */}
          <NotificationCenter onNavigate={handleNotificationNavigate} />

          {/* The assistant (panel, prompt dock, ⌘I / Ctrl+I) only for a user who may use it:
              for anyone else its session bootstrap is a 403 on every page. */}
          {canUseAssistant && (
            <>
              <FeatureErrorBoundary feature="ChatPanel">
                <ChatPanel />
              </FeatureErrorBoundary>

              {/* "Ask the assistant" box at the bottom of ordinary pages, and ⌘I / Ctrl+I. */}
              <FeatureErrorBoundary feature="AgentPromptDock">
                <AgentPromptDock inset={mainContentMargin} />
              </FeatureErrorBoundary>
              <AgentPromptShortcut />
            </>
          )}

          {/* Asset Bin Panel */}
          <AssetBinPanel />
          {/* The assistant's Asset Bin tools (add assets, run a pipeline on them). */}
          <AssetBinAgentTools />

          {/* Downloads: restore dialog, progress tray, notification refresh. */}
          <DownloadsHost />

          {/* Warm only tenant-scoped entity navigation metadata; never entity rows. */}
          <EntityCatalogPrefetch />

          {/* Main Content - Router Outlet with Dynamic Margin */}
          <main
            id="main-content"
            tabIndex={-1}
            ref={setScrollElement}
            // scrollbar-gutter:stable reserves the vertical scrollbar's space so
            // it never toggles the content width. Without it, a layout that grows
            // past the viewport height makes the scrollbar appear, shrinking the
            // content width by ~15px — which can re-cross a react-grid-layout
            // responsive breakpoint, reflow, remove the scrollbar, and oscillate
            // (the dashboard "widgets flickering on/off" near a breakpoint width).
            className="flex-1 relative z-10 px-4 py-4 pt-20 overflow-y-auto scrollbar-thin [scrollbar-gutter:stable]"
            style={mainContentMargin}
          >
            <AppScrollProvider value={scrollElement}>
              {/* Tenant Context Banner — shown when platform admin is in a switched tenant */}
              <TenantContextBanner />
              <Outlet />
              {canUseAssistant && <AgentPromptDockSpacer />}
            </AppScrollProvider>
          </main>

          {/* Command Palette */}
          <CommandPalette isOpen={isCommandPaletteOpen} onClose={closeCommandPalette} />

          {/* Upload Modal + persistent tray (click-away progress surface) */}
          <UploadModal isOpen={isUploadModalOpen} onClose={closeModal} />
          <UploadTray />

          {/* Overlay for mobile sidebars */}
          {isLeftSidebarOpen && (
            <div
              className="fixed inset-0 bg-overlay-light overlay-blur z-[17] md:hidden animate-fade-in"
              onClick={closeAllSidebars}
              aria-hidden="true"
            />
          )}
        </div>
      </ChatRuntimeMount>
      {/* The floating "?", after the layout as on main (main's OnboardingProvider mounted it
          there; the Spaces provider does not). */}
      <FeatureErrorBoundary feature="Onboarding" fallback={<span hidden />}>
        <FloatingHelpLauncher />
      </FeatureErrorBoundary>
    </OnboardingProvider>
  );
}
