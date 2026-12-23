/**
 * AssetDetailPage Component
 *
 * Main route component for the asset detail page.
 *
 * @requirements 1.2, 1.3, 1.4, 12.1, 12.5, 18.1, 18.3
 */

import { useEffect, useCallback, useMemo, useRef, useState } from 'react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { AlertCircle, ArrowLeft, RefreshCw } from 'lucide-react';
import { ApiError } from '@/shared/api';
import { isReframeEnabled } from '@/config/awsConfig';
import { useAgentDockVisible } from '@/features/chat/dock';
import { AssetDetailLayout } from './layout/AssetDetailLayout';
import { assetDetailFrameClass } from './assetDetailFrame';
import { AssetDetailHeader } from './header/AssetDetailHeader';
import { LeftObjectPanel } from './panels/LeftObjectPanel';
import { RightMetadataPanel } from './panels/RightMetadataPanel';
import { PlayerContainer } from './players/PlayerContainer';
import { VideoStage } from './players/video/VideoStage';
import { CropLaneViewerPortal } from '../reframe/CropLaneViewer';
import { ReframeEditorPortal } from '../reframe/ReframeEditor';
import { AssetDetailInitialLoad } from './AssetDetailInitialLoad';
import { searchMatchSpan, type LinkedRangePart } from '@/shared/player/searchMatchBar';
import { useDeepLinkSeek } from '../hooks/useDeepLinkSeek';
import { StatusStrip } from './StatusStrip';
import { KeyboardShortcutsOverlay } from './KeyboardShortcutsOverlay';
import { ThumbnailCropDialog } from './ThumbnailCropDialog';
import { LinkAsVersionDialog } from './LinkAsVersionDialog';
import { UpscaleAssetDialog } from '@/features/ai/models/components/UpscaleAssetDialog';
import { AssetRetentionLine } from './AssetRetentionLine';
import {
  AssetDetailHeaderSkeleton,
  ResizablePanelSkeleton,
  PlayerContainerSkeleton,
} from './skeletons';
import { useAsset } from '../api/queries';
import { useLiveWhileUploading } from '../hooks/useLiveWhileUploading';
import { useAssetDetailKeyboard } from '../hooks/useAssetDetailKeyboard';
import { useResponsiveLayout } from '../hooks/useResponsiveLayout';
import {
  useAssetDetailTabSearchSync,
  type AssetDetailTabSearchOptions,
  type AssetDetailTabSearchPatch,
} from '../hooks/useAssetDetailTabSearchSync';
import {
  useLeftPanelOpen,
  useRightPanelOpen,
  useLeftPanelWidth,
  useRightPanelWidth,
  useViewHistory,
  useNavigationContext,
  useAssetDetailActions,
  PANEL_MIN_WIDTH,
  PANEL_MAX_WIDTH,
  PANEL_DEFAULT_WIDTH,
} from '../store/assetDetailStore';
import { matchPreset, type SelectableLayoutPreset } from '../store/layout-presets';
import { useLayoutPresetGeometry } from '../hooks/useLayoutPresetGeometry';
import { LayoutPresetSwitcher } from './layout/LayoutPresetSwitcher';
import { usePlayerShuttle, type PlayerControls } from '@/shared/player';
import { resolveAssetFrameRate } from '@/shared/utils/assetFrameRate';
import { isLiveSourceAsset } from '../utils/liveSource';
import {
  SegmentEditorGuardProvider,
  useSegmentEditorGuard,
} from '../context/SegmentEditorGuardContext';
import type { LeftPanelTabId, RightPanelTabId } from '../constants';
import { AssetWallClockProvider } from '../hooks/useAssetTimeFormat';

export interface AssetDetailPageProps {
  /** Asset ID from route params */
  assetId: string;
  /** Navigate back handler */
  onBack?: () => void;
  /** In-app navigation for breadcrumb links */
  onBreadcrumbNavigate?: (href: string) => void;
  /** Navigate to asset handler */
  onNavigateToAsset?: (assetId: string) => void;
  /**
   * Open the video editor for this asset. Only surfaced in the header when the
   * asset is a video — the button must not appear for any other asset type.
   */
  onOpenEditor?: () => void;
  /**
   * Start playback at this offset in seconds (the `?t=` deep link).
   *
   * Applied once the player reports ready, and deliberately AFTER the player's own
   * resume-from-last-position: an explicit link to a moment must not be overridden
   * by wherever the user last stopped watching.
   */
  startSeconds?: number;
  /**
   * The matched moment's OUT point, in seconds (route `?te=`).
   *
   * Only meaningful with `startSeconds`: together they are the span a search result said
   * matched, which the player marks so the user can see how far the match extends rather
   * than only landing inside it.
   */
  matchEndSeconds?: number;
  /**
   * The parts of a joined interview (route `?parts=`), drawn as separate spans in the
   * player's scrubber with the ad breaks as gaps. Marks the span as an interview.
   */
  rangeParts?: LinkedRangePart[] | null;
  /**
   * Where the range begins when the link opens later (route `?ts=`): an interview opened
   * at the guest's first turn still marks its lead-in.
   */
  rangeStartSeconds?: number;
  /** The guest's first turn (route `?gj=`), marked "guest joins" on the range bar. */
  guestJoinsSeconds?: number;
  /** Whether the legacy `rep` search target should default the left tab to Files. */
  hasRepresentationFocus?: boolean;
  /** Canonical left inspector tab from the route search. */
  leftTab?: LeftPanelTabId;
  /** Canonical right inspector tab from the route search. */
  rightTab?: RightPanelTabId;
  /** Whether this history entry already applied its explicit tab intent. */
  tabSearchConsumed?: boolean;
  /** Patch the route search while preserving every other asset parameter. */
  onTabSearchChange?: (
    patch: AssetDetailTabSearchPatch,
    options?: AssetDetailTabSearchOptions
  ) => void;
}

/**
 * Loading skeleton for the page
 */
function AssetDetailSkeleton() {
  return (
    <div className="flex flex-col h-full">
      {/* Header skeleton */}
      <AssetDetailHeaderSkeleton />

      {/* Content skeleton */}
      <div className="flex flex-1 min-h-0 overflow-hidden">
        {/* Left panel skeleton */}
        <ResizablePanelSkeleton position="left" width={320} />

        {/* Center skeleton */}
        <div className="flex-1">
          <PlayerContainerSkeleton />
        </div>

        {/* Right panel skeleton */}
        <ResizablePanelSkeleton position="right" width={320} />
      </div>
    </div>
  );
}

/**
 * Error state component
 *
 * 403 and 404 get a dedicated, honest message: the API deliberately answers
 * with a UNIFORM 403 whether the asset is missing or the caller lacks access
 * (the authorizer is fail-closed — a distinct not-found would hand an
 * unauthorized caller an existence oracle). Showing the raw "Access denied"
 * sent operators chasing permission problems for assets that were simply
 * deleted or mistyped, so the UI names both possibilities and offers the way
 * back instead of a retry that can never succeed.
 *
 * Exported for the route's `errorComponent`: the route LOADER prefetches the
 * asset, so a deep link to an absent/denied asset throws before this page
 * ever mounts — without the export, that path fell to the generic
 * "Page Not Found" card, which is about pages, not assets.
 */
export function AssetDetailError({
  error,
  onRetry,
  onBack,
}: {
  error: Error;
  onRetry: () => void;
  onBack?: () => void;
}) {
  const { t } = useI18n(['assets', 'common']);

  const status = error instanceof ApiError ? error.status : undefined;
  const notFoundOrDenied = status === 403 || status === 404;

  const buttonClass = clsx(
    'flex items-center gap-2 px-4 py-2 rounded-lg',
    'transition-colors duration-150',
    'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
  );

  return (
    <div className={clsx('flex flex-col items-center justify-center h-full p-8', 'bg-surface')}>
      <AlertCircle className="w-16 h-16 text-danger mb-4" />
      <h2 className="text-xl font-semibold text-text mb-2">
        {notFoundOrDenied ? t('DETAIL.NOT_FOUND_OR_NO_ACCESS_TITLE') : t('DETAIL.FAILED_TO_LOAD')}
      </h2>
      <p className="text-sm text-text-secondary mb-6 text-center max-w-md">
        {notFoundOrDenied
          ? t('DETAIL.NOT_FOUND_OR_NO_ACCESS_BODY')
          : error.message || t('DETAIL.LOAD_ERROR_GENERIC')}
      </p>
      <div className="flex items-center gap-3">
        {onBack && (
          <button
            type="button"
            onClick={onBack}
            className={clsx(buttonClass, 'bg-overlay-light hover:bg-overlay-light/80 text-text')}
          >
            <ArrowLeft className="w-4 h-4" />
            {t('DETAIL.BACK_TO_ASSETS')}
          </button>
        )}
        {!notFoundOrDenied && (
          <button
            type="button"
            onClick={onRetry}
            className={clsx(buttonClass, 'bg-primary hover:bg-primary/90 text-text-on-primary')}
          >
            <RefreshCw className="w-4 h-4" />
            {t('ACTIONS.TRY_AGAIN')}
          </button>
        )}
      </div>
    </div>
  );
}

/**
 * Asset-detail route boundary. Preloading stays mounted independently of the asset
 * response, active tab, panel state, and video timeline state.
 */
export function AssetDetailPage(props: AssetDetailPageProps) {
  return (
    <SegmentEditorGuardProvider>
      <AssetDetailInitialLoad assetId={props.assetId} />
      {/* A live source on a real clock shows its times as time of day. */}
      <AssetWallClockProvider assetId={props.assetId}>
        <AssetDetailPageContent {...props} />
      </AssetWallClockProvider>
    </SegmentEditorGuardProvider>
  );
}

function AssetDetailPageContent({
  assetId,
  onBack,
  onBreadcrumbNavigate,
  onNavigateToAsset,
  onOpenEditor,
  startSeconds,
  matchEndSeconds,
  rangeParts = null,
  rangeStartSeconds,
  guestJoinsSeconds,
  leftTab,
  rightTab,
  hasRepresentationFocus = false,
  tabSearchConsumed = false,
  onTabSearchChange,
}: AssetDetailPageProps) {
  // Fetch asset data
  const { data: asset, isLoading, isError, error, refetch } = useAsset(assetId);
  // An asset whose upload is still arriving grows while the page is open (a streaming
  // transcript lands chunk by chunk): keep its lanes and its own record current.
  useLiveWhileUploading(assetId, asset);

  // Store state
  const viewHistory = useViewHistory();
  const navigationContext = useNavigationContext();
  const actions = useAssetDetailActions();
  const { requestTransition } = useSegmentEditorGuard();
  const leftPanelOpen = useLeftPanelOpen();
  const rightPanelOpen = useRightPanelOpen();
  const leftPanelWidth = useLeftPanelWidth();
  const rightPanelWidth = useRightPanelWidth();

  // Measures the layout row so the fraction-based presets stay a fraction.
  const { rowRef, rowWidth, getRowWidth } = useLayoutPresetGeometry();

  // The preset the geometry ACTUALLY matches, not the label last written. A drag
  // sets `custom` in the store, but a drag that happens to land back on a preset's
  // width should light that preset up again — deriving keeps the switcher honest
  // in both directions.
  const activeLayoutPreset = useMemo(
    () =>
      matchPreset(
        { leftPanelOpen, rightPanelOpen, leftPanelWidth, rightPanelWidth },
        {
          rowWidth,
          minWidth: PANEL_MIN_WIDTH,
          maxWidth: PANEL_MAX_WIDTH,
          defaultWidth: PANEL_DEFAULT_WIDTH,
        }
      ),
    // `rowWidth` is load-bearing: a fractional preset cannot be matched until the
    // row has been measured, and on a reload the widths come back from
    // localStorage before that happens — without it the switcher highlighted
    // nothing while `metadata` was plainly in effect.
    [leftPanelOpen, rightPanelOpen, leftPanelWidth, rightPanelWidth, rowWidth]
  );

  const handleSelectLayoutPreset = useCallback(
    (preset: SelectableLayoutPreset) => {
      void requestTransition(() => actions.applyLayoutPreset(preset, getRowWidth()));
    },
    [actions, getRowWidth, requestTransition]
  );

  // Thumbnail art-direction dialog (image assets only).
  const [isCropDialogOpen, setIsCropDialogOpen] = useState(false);
  const [isLinkDialogOpen, setIsLinkDialogOpen] = useState(false);
  const [isUpscaleOpen, setIsUpscaleOpen] = useState(false);

  // Reframe mode: crop plans for social ratios over the video (video assets only). The
  // editor portals into two slots the VideoStage always mounts, so toggling it never
  // remounts the player.
  const [reframeOpen, setReframeOpen] = useState(false);
  const [reframeOverlaySlot, setReframeOverlaySlot] = useState<HTMLDivElement | null>(null);
  const [reframeToolbarSlot, setReframeToolbarSlot] = useState<HTMLDivElement | null>(null);

  // Ref to hold player controls - will be set by PlayerContainer
  const playerControlsRef = useRef<PlayerControls | null>(null);

  // Callback to receive player controls from PlayerContainer
  //
  // Readiness is stored as WHICH asset is ready plus a generation counter, not a
  // boolean. The asset identity is what lets the deep-link seek below live in a parent
  // effect without needing a reset effect to clear a stale `true` when the asset
  // changes — a new asset simply does not match until its own player reports in.
  //
  // The generation counter exists because the player can be REPLACED underneath a
  // stationary asset: a playback url is a presigned CloudFront url, so a background
  // refetch produces a fresh signature for the same media, the player re-initializes,
  // and the new instance starts at 0. Each ready report bumps the generation, which
  // re-runs the seek effect below against the new instance. Without it, a moment link
  // visibly lands on its timecode and then jumps back to the top of the media a second
  // later, which is how this was found.
  //
  // A parent effect is the point: a child's effects commit before its parent's, so a
  // seek scheduled this way lands after the player's own ready effect, including the
  // resume-from-last-position that effect performs. Seeking straight from this callback
  // would be overwritten by it, and a moment link would silently open at wherever the
  // user last stopped.
  const [playerReady, setPlayerReady] = useState<{ assetId: string; generation: number } | null>(
    null
  );
  const handlePlayerReady = useCallback(
    (controls: PlayerControls) => {
      playerControlsRef.current = controls;
      setPlayerReady((prev) => ({ assetId, generation: (prev?.generation ?? 0) + 1 }));
    },
    [assetId]
  );

  // Apply the `?t=` deep link once, per (asset, offset, player instance) triple.
  //
  // Once, because re-applying on every render would fight the user the moment they
  // scrubbed away from it. Per triple rather than per mount, so clicking a second
  // moment on the SAME asset still seeks — the component does not remount, and a plain
  // "already seeked" latch would ignore every subsequent moment — and so a replacement
  // player instance gets the offset applied again rather than silently starting at 0.
  useDeepLinkSeek({
    assetId,
    ready: playerReady,
    startSeconds,
    controlsRef: playerControlsRef,
  });

  // The linked range in the player's scrubber: a search match, or an interview's span
  // (with its parts) when the link carried `?parts=`. One value for both players below.
  const matchSpan = useMemo(
    () =>
      searchMatchSpan(startSeconds, matchEndSeconds, rangeParts, {
        rangeStartSeconds,
        guestJoinsSeconds,
      }),
    [startSeconds, matchEndSeconds, rangeParts, rangeStartSeconds, guestJoinsSeconds]
  );

  // JKL shuttle transport (Space/K toggle, J/L shuttle, ,/. frame step).
  //
  // Frame stepping steps by ONE FRAME, so it needs the media's real rate. This
  // read used to be `asset.typeMetadata?.frameRate ?? 25` against a
  // `typeMetadata` that `GET /assets/{id}` never returned, so every asset stepped
  // at 25 fps: 40 ms per press on 29.97 fps media instead of 33.4 ms, drifting
  // further from a frame boundary with every step. `transformApiAsset` now derives
  // `typeMetadata` from the representations' technical maps, and the rate is
  // resolved to its rational form here.
  //
  // The fallback stays 25 for the SHUTTLE only, because a step needs some
  // interval to move by and a stopped transport is worse than a coarse one. It is
  // not used for anything a user reads — displayed positions go through
  // `formatMediaPosition`, which renders millisecond media time when the rate is
  // unknown rather than labelling frames that were never counted.
  const frameRate = resolveAssetFrameRate(asset);
  const { bumpShuttle, toggleTransport, stepFrame } = usePlayerShuttle({
    controlsRef: playerControlsRef,
    frameRate: frameRate?.value ?? 25,
  });

  // Responsive layout
  const {
    showBothPanels,
    inlineSinglePanel,
    tabletStacked,
    activePanel,
    toggleActivePanel,
    setActivePanel,
    compactHeader,
    minimalHeader,
    truncateBreadcrumb,
  } = useResponsiveLayout();
  // Phone widths stack the selected panel under the stage, like tablets do: the panel
  // must fill that column. At its resizable desktop width it overflowed a 300 px
  // column and was cut off at the right edge.
  const fillPanels = tabletStacked || (!showBothPanels && !inlineSinglePanel);
  const dockVisible = useAgentDockVisible();

  const { selectLeftTab, selectRightTab } = useAssetDetailTabSearchSync({
    assetId,
    assetType: asset?.type,
    leftTab,
    rightTab,
    hasRepresentationFocus,
    searchConsumed: tabSearchConsumed,
    setActivePanel,
    onSearchChange: onTabSearchChange,
  });

  const handleToggleActivePanel = useCallback(() => {
    void requestTransition(toggleActivePanel);
  }, [requestTransition, toggleActivePanel]);
  const handleSetActivePanel = useCallback(
    (panel: 'left' | 'right') => {
      void requestTransition(() => setActivePanel(panel));
    },
    [requestTransition, setActivePanel]
  );

  // Add to view history on mount
  useEffect(() => {
    if (asset) {
      actions.addToHistory({
        assetId: asset.assetId,
        assetName: asset.name,
        thumbnail: asset.thumbnailUrl,
        assetType: asset.type,
      });
    }
  }, [asset, actions]);

  // Navigation handlers
  const handlePrevious = useCallback(() => {
    const prevId = actions.navigateToPrevious();
    if (prevId && onNavigateToAsset) {
      void requestTransition(() => onNavigateToAsset(prevId));
    }
  }, [actions, onNavigateToAsset, requestTransition]);

  const handleNext = useCallback(() => {
    const nextId = actions.navigateToNext();
    if (nextId && onNavigateToAsset) {
      void requestTransition(() => onNavigateToAsset(nextId));
    }
  }, [actions, onNavigateToAsset, requestTransition]);

  const handleNavigateToAsset = useCallback(
    (id: string) => {
      if (onNavigateToAsset) {
        void requestTransition(() => onNavigateToAsset(id));
      }
    },
    [onNavigateToAsset, requestTransition]
  );

  const handleBack = useCallback(() => {
    if (onBack) void requestTransition(onBack);
  }, [onBack, requestTransition]);

  const handleOpenEditor = useCallback(() => {
    if (onOpenEditor) void requestTransition(onOpenEditor);
  }, [onOpenEditor, requestTransition]);

  // Fullscreen toggle - connected to player controls
  const handleToggleFullscreen = useCallback(() => {
    playerControlsRef.current?.toggleFullscreen?.();
  }, []);

  // Mute toggle - connected to player controls
  const handleToggleMute = useCallback(() => {
    playerControlsRef.current?.toggleMute?.();
  }, []);

  // Relative seek (delta in seconds) — native player-relative seek, no
  // stale-time math needed.
  const handleSeek = useCallback((delta: number) => {
    playerControlsRef.current?.seekBy(delta);
  }, []);

  // Absolute seek - used by transcript/scene click-to-seek in the right panel
  const handleSeekTo = useCallback((time: number) => {
    playerControlsRef.current?.seek(time);
  }, []);

  // Keyboard shortcuts
  // On a video, Omakase's own shortcuts handle every player key (inPlayerControls).
  const playerOwnsKeys = asset?.type === 'video';
  const { showShortcutsOverlay, closeShortcutsOverlay, shortcuts } = useAssetDetailKeyboard({
    enabled: !isLoading && !isError,
    onNavigatePrevious: handlePrevious,
    onNavigateNext: handleNext,
    onToggleTransport: toggleTransport,
    onShuttle: bumpShuttle,
    onStepFrame: stepFrame,
    onFullscreenToggle: handleToggleFullscreen,
    onMuteToggle: handleToggleMute,
    onSeek: handleSeek,
    onSelectLayoutPreset: showBothPanels ? handleSelectLayoutPreset : undefined,
    playerOwnsKeys,
  });

  // Loading state
  if (isLoading) {
    return <AssetDetailSkeleton />;
  }

  // Error state
  if (isError && error) {
    return <AssetDetailError error={error} onRetry={() => refetch()} onBack={onBack} />;
  }

  // No data
  if (!asset) {
    return (
      <AssetDetailError
        error={new Error('Asset not found')}
        onRetry={() => refetch()}
        onBack={onBack}
      />
    );
  }

  return (
    <>
      {/*
        Container with fixed height calculation to prevent scrolling.
        Height = viewport height - topbar (80px) - padding (32px = py-4 * 2)
        This ensures the video player fills available space without overflow.
      */}
      <div className={assetDetailFrameClass({ fillPanels, dockVisible })}>
        <AssetDetailLayout
          rowRef={rowRef}
          showBothPanels={showBothPanels}
          inlineSinglePanel={inlineSinglePanel}
          tabletStacked={tabletStacked}
          activePanel={activePanel}
          onToggleActivePanel={handleToggleActivePanel}
          onSetActivePanel={handleSetActivePanel}
          header={
            <>
              <AssetDetailHeader
                asset={asset}
                navigationContext={navigationContext}
                viewHistory={viewHistory}
                onBack={onBack ? handleBack : undefined}
                onBreadcrumbNavigate={
                  onBreadcrumbNavigate
                    ? (href) => void requestTransition(() => onBreadcrumbNavigate(href))
                    : undefined
                }
                onPrevious={handlePrevious}
                onNext={handleNext}
                onNavigateToAsset={handleNavigateToAsset}
                onSetThumbnail={
                  asset.type === 'image' && asset.url ? () => setIsCropDialogOpen(true) : undefined
                }
                onLinkAsVersion={onNavigateToAsset ? () => setIsLinkDialogOpen(true) : undefined}
                onUpscale={
                  (asset.type === 'image' || asset.type === 'video') && !isLiveSourceAsset(asset)
                    ? () => setIsUpscaleOpen(true)
                    : undefined
                }
                onOpenEditor={
                  // The editor cuts a fixed-length file; a live source is still growing.
                  asset.type === 'video' && onOpenEditor && !isLiveSourceAsset(asset)
                    ? handleOpenEditor
                    : undefined
                }
                onToggleReframe={
                  // A deployment with reframing off (deploy-config `reframe.enabled`)
                  // offers no Reframe mode at all.
                  asset.type === 'video' && isReframeEnabled()
                    ? () => setReframeOpen((open) => !open)
                    : undefined
                }
                reframeOpen={reframeOpen}
                compact={compactHeader || minimalHeader}
                wrapActions={minimalHeader}
                truncateBreadcrumb={truncateBreadcrumb}
                layoutSwitcher={
                  // Only meaningful where there are two panels to arrange; below
                  // xl the page is single-panel and the presets have no effect.
                  showBothPanels ? (
                    <LayoutPresetSwitcher
                      activePreset={activeLayoutPreset}
                      onSelect={handleSelectLayoutPreset}
                    />
                  ) : undefined
                }
              />
              <StatusStrip
                collections={asset.collections ?? []}
                projects={asset.projects ?? []}
                retention={<AssetRetentionLine connectorId={asset.connectorId} />}
              />
            </>
          }
          leftPanel={
            <LeftObjectPanel asset={asset} onTabChange={selectLeftTab} fillWidth={fillPanels} />
          }
          centerContent={
            // No action overlay over the player: download, fullscreen and the
            // overflow menu are the asset header's job, and a second copy
            // floating over the media only competed with the player's own
            // controls for the same corner.
            //
            // A video's marker lanes sit in their own card BELOW the player, never inside
            // it, and the two share the column dynamically: the timeline takes what its
            // lanes need (capped so the video stays usable), the video fits the rest at
            // its own aspect ratio. See VideoStage.
            asset.type === 'video' ? (
              <VideoStage
                assetId={asset.assetId}
                typeMetadata={asset.typeMetadata}
                onSeek={handleSeekTo}
                overlaySlotRef={setReframeOverlaySlot}
                toolbarSlotRef={setReframeToolbarSlot}
              >
                <PlayerContainer
                  asset={asset}
                  onControlsReady={handlePlayerReady}
                  matchSpan={matchSpan}
                  startSeconds={startSeconds}
                />
              </VideoStage>
            ) : (
              <div className="relative h-full flex flex-col min-h-0 overflow-hidden">
                <div className="flex-1 min-h-0 overflow-hidden">
                  <PlayerContainer
                    asset={asset}
                    onControlsReady={handlePlayerReady}
                    matchSpan={matchSpan}
                  />
                </div>
              </div>
            )
          }
          rightPanel={
            <RightMetadataPanel
              asset={asset}
              onTabChange={selectRightTab}
              onSeek={handleSeekTo}
              editorPlacement={showBothPanels || inlineSinglePanel ? 'inline' : 'drawer'}
              fillWidth={fillPanels}
            />
          }
        />
      </div>

      {/* A selected crop-plan segment shows its box on the player; Reframe mode draws
        its own, editable, one instead. */}
      {!reframeOpen && asset.type === 'video' && reframeOverlaySlot ? (
        <CropLaneViewerPortal
          slot={reframeOverlaySlot}
          assetId={asset.assetId}
          typeMetadata={asset.typeMetadata}
        />
      ) : null}

      {reframeOpen && asset.type === 'video' && reframeOverlaySlot && reframeToolbarSlot ? (
        <ReframeEditorPortal
          asset={{ ...asset, ownerId: asset.createdBy ?? null }}
          onSeek={handleSeekTo}
          overlaySlot={reframeOverlaySlot}
          toolbarSlot={reframeToolbarSlot}
        />
      ) : null}

      {/* Keyboard shortcuts overlay */}
      <KeyboardShortcutsOverlay
        isOpen={showShortcutsOverlay}
        onClose={closeShortcutsOverlay}
        shortcuts={shortcuts}
      />

      {/* Merge this asset into another as its next version. The
          asset is gone afterwards, so the page moves to the target. */}
      {(asset.type === 'image' || asset.type === 'video') && (
        <UpscaleAssetDialog
          isOpen={isUpscaleOpen}
          onClose={() => setIsUpscaleOpen(false)}
          asset={{ id: asset.assetId, name: asset.name, type: asset.type }}
        />
      )}

      {onNavigateToAsset && (
        <LinkAsVersionDialog
          isOpen={isLinkDialogOpen}
          onClose={() => setIsLinkDialogOpen(false)}
          assetId={asset.assetId}
          assetName={asset.name}
          onLinked={(targetAssetId) => onNavigateToAsset(targetAssetId)}
        />
      )}

      {/* Thumbnail art direction (image assets only) */}
      {asset.type === 'image' && (
        <ThumbnailCropDialog
          isOpen={isCropDialogOpen}
          onClose={() => setIsCropDialogOpen(false)}
          asset={asset}
        />
      )}
    </>
  );
}
