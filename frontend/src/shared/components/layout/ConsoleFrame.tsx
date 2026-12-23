import { TopBar } from '@/shared/components/layout/TopBar';
import { LeftMenuSidebar } from '@/shared/components/layout/LeftMenuSidebar';
import { CommandPalette } from '@/shared/components/ui/CommandPalette';
import { UploadModal, useUploadModalControls } from '@/features/uploads';
import { ChatPanel, useChatActions } from '@/features/chat';
import { useCanUseAssistant } from '@/features/chat/hooks/useCanUseAssistant';
import { AgentPromptDock, AgentPromptDockSpacer, AgentPromptShortcut } from '@/features/chat/dock';
import { useActiveDownloadCount } from '@/features/downloads/utils/activity';
import {
  AssetBinAgentTools,
  AssetBinPanel,
  useAssetBinCount,
  useAssetBinActions,
  useAssetBinIsOpen,
  useAssetBinPanelWidth,
} from '@/features/asset-bin';
import { ShellChrome } from '@/features/spaces/components/ShellChrome';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import {
  useLeftMenuSidebarWidth,
  useIsLeftSidebarOpen,
  useLeftSidebarWidth,
  useLayoutActions,
} from '@/stores/layoutStore';
import { useCommandPalette } from '@/hooks/useCommandPalette';
import { useAuthUser } from '@/features/auth';
import { Outlet } from '@tanstack/react-router';
import { useMemo, useState } from 'react';
import { AppScrollProvider } from '@/shared/components/layout/AppScrollContext';
import { usePermission } from '@/authorization';
// Leaf module, not the entities barrel: ConsoleFrame is shell code mounted on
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

export function ConsoleFrame() {
  const canUseAssistant = useCanUseAssistant();

  // The <main> scroll container — exposed via AppScrollContext so
  // virtualized grids can target it (with scrollMargin).
  const [scrollElement, setScrollElement] = useState<HTMLElement | null>(null);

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
  const { toggleBin } = useAssetBinActions();
  const activeDownloads = useActiveDownloadCount();

  // Chat store
  const { toggleChat } = useChatActions();

  // Command Palette with Cmd+K / Ctrl+K shortcut
  const { isOpen: isCommandPaletteOpen, close: closeCommandPalette } = useCommandPalette();

  // Upload modal state lives in the app-wide upload manager (provider lives
  // in the shell above) so in-flight batches survive modal close + navigation.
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

  return (
    <ShellChrome testId="console-frame" contained>
      {/* Left Menu Icon Sidebar */}
      <LeftMenuSidebar />

      {/* Console's controls (search, upload, assistant, Bin) fill the shell bar's centre slot. */}
      <TopBar
        onUploadClick={handleUpload}
        onChatClick={handleChatClick}
        onBinClick={handleBinClick}
        binCount={binCount}
        activeJobCount={activeDownloads}
      />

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
        className="flex-1 relative z-10 px-4 py-4 overflow-y-auto scrollbar-thin [scrollbar-gutter:stable]"
        style={mainContentMargin}
      >
        <AppScrollProvider value={scrollElement}>
          <Outlet />
          {canUseAssistant && <AgentPromptDockSpacer />}
        </AppScrollProvider>
      </main>

      {/* Command Palette */}
      <CommandPalette isOpen={isCommandPaletteOpen} onClose={closeCommandPalette} />

      {/* Upload Modal (the persistent tray lives in the shell) */}
      <UploadModal isOpen={isUploadModalOpen} onClose={closeModal} />

      {/* Overlay for mobile sidebars */}
      {isLeftSidebarOpen && (
        <div
          className="fixed inset-0 bg-overlay-light overlay-blur z-[17] md:hidden animate-fade-in"
          onClick={closeAllSidebars}
          aria-hidden="true"
        />
      )}
    </ShellChrome>
  );
}
