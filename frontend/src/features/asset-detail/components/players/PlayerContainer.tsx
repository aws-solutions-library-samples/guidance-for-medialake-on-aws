/**
 * PlayerContainer Component
 *
 * Dynamically loads the appropriate player based on asset type.
 * Wraps in React.Suspense with loading fallback and error boundary.
 *
 * @requirements 3.10, 3.11, 14.2
 */

import { Suspense, Component, ReactNode, lazy, memo, useEffect, useMemo } from 'react';
import { createPortal } from 'react-dom';
import { clsx } from 'clsx';
import { AlertCircle, RefreshCw, Loader2 } from 'lucide-react';
import { logger } from '@/utils/logger';
import { useI18n } from '@/i18n';
import { Button } from '@/shared/components/ui/primitives';
import { getPlayerForAssetType, PLAYER_REGISTRY } from '../../utils/player-registry';
import type { SearchMatchSpan } from '@/shared/player/searchMatchBar';
import { useAssetPlayback, useSignedLocationUrl, useVersionPlaybackUrl } from '../../api/playback';
import { useAssetDetailActions, usePlaybackSelection } from '../../store/assetDetailStore';
import { isGoneFromStore, isLiveSourceAsset } from '../../utils/liveSource';
import { PLAYER_SETTLE_FALLBACK_MS } from '../../constants';
import { usePlayerFooterSlot } from './video/playerFooterSlot';

/** Split like the registry's players: it carries the Omakase bundle. */
const LiveSourcePlayer = lazy(() => import('./video/LiveSourcePlayer'));
import type { Asset, AssetType } from '../../types';
import type { PlayerEvents, PlayerControls } from '../../types/player.types';

export interface PlayerContainerProps {
  /** Asset to display */
  asset: Asset;
  /** Player event handlers */
  events?: Partial<PlayerEvents>;
  /** Optional className for additional styling */
  className?: string;
  /** Callback when player controls are ready */
  onControlsReady?: (controls: PlayerControls) => void;
  /**
   * The span a search result matched, for the player's search-match marker bar.
   *
   * Passed through rather than read from the route here: this component is also mounted
   * from the review and editor surfaces, which have no search context.
   */
  matchSpan?: SearchMatchSpan | null;
  /**
   * Where the page opens, in seconds (the route's `?t=`) — passed to the player so it can show
   * the frame at that moment before the video plays. Independent of `matchSpan`: a bare `?t=`
   * has no end and therefore no span.
   */
  startSeconds?: number;
  /**
   * Mounted outside the asset page (an entity page's card or hero, through
   * `EmbeddedAssetPlayer`): no frame of its own, no page "settled" signal, and players
   * that keep their time and keys to themselves (see `PlayerProps.embedded`).
   */
  embedded?: boolean;
}

/**
 * Loading skeleton for player
 */
function PlayerSkeleton() {
  const { t } = useI18n(['assets']);

  return (
    <div className={clsx('flex flex-col items-center justify-center h-full', 'bg-surface')}>
      <Loader2 className="w-12 h-12 animate-spin text-text-secondary mb-4" />
      <p className="text-sm text-text-secondary">{t('PLAYER.LOADING')}</p>
    </div>
  );
}

/**
 * Error boundary state
 */
interface ErrorBoundaryState {
  hasError: boolean;
  error: Error | null;
}

/**
 * Error boundary props
 */
interface ErrorBoundaryProps {
  children: ReactNode;
  assetName: string;
  onRetry: () => void;
  t: (key: string) => string;
}

/**
 * Error boundary for player components
 */
class PlayerErrorBoundary extends Component<ErrorBoundaryProps, ErrorBoundaryState> {
  constructor(props: ErrorBoundaryProps) {
    super(props);
    this.state = { hasError: false, error: null };
  }

  static getDerivedStateFromError(error: Error): ErrorBoundaryState {
    return { hasError: true, error };
  }

  componentDidCatch(error: Error, errorInfo: React.ErrorInfo) {
    // Log error to monitoring service
    logger.error('Player error', {
      errorName: error.name,
      errorMessage: error.message,
      componentStack: errorInfo.componentStack || '',
      assetName: this.props.assetName,
    });
  }

  handleRetry = () => {
    this.setState({ hasError: false, error: null });
    this.props.onRetry();
  };

  render() {
    if (this.state.hasError) {
      const { t } = this.props;
      return (
        <div
          className={clsx(
            'flex flex-col items-center justify-center h-full p-8',
            'bg-status-error-bg'
          )}
        >
          <AlertCircle className="w-12 h-12 text-status-error-text mb-4" />
          <h3 className="text-lg font-semibold text-text mb-2">{t('PLAYER.FAILED_TO_LOAD')}</h3>
          <p className="text-sm text-text-secondary mb-4 text-center max-w-md">
            {t('PLAYER.LOADING_ERROR_DESCRIPTION').replace('{{assetName}}', this.props.assetName)}
          </p>

          {/* Troubleshooting suggestions */}
          <div className="text-sm text-text-secondary mb-6">
            <p className="font-medium mb-2">{t('PLAYER.TRY_FOLLOWING')}</p>
            <ul className="list-disc list-inside space-y-1">
              <li>{t('PLAYER.REFRESH_PAGE')}</li>
              <li>{t('PLAYER.CHECK_FORMAT')}</li>
              <li>{t('PLAYER.DOWNLOAD_LOCAL')}</li>
            </ul>
          </div>

          <button
            type="button"
            onClick={this.handleRetry}
            className={clsx(
              'flex items-center gap-2 px-4 py-2 rounded-lg',
              'bg-primary hover:bg-primary/90 text-text-on-primary',
              'transition-colors duration-150',
              'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
            )}
          >
            <RefreshCw className="w-4 h-4" />
            {t('ACTIONS.TRY_AGAIN')}
          </button>

          {/* Error details (collapsed by default) */}
          {this.state.error && (
            <details className="mt-4 text-xs text-text-secondary/50">
              <summary className="cursor-pointer hover:underline">
                {t('PLAYER.TECHNICAL_DETAILS')}
              </summary>
              <pre className="mt-2 p-2 rounded bg-surface overflow-auto max-w-md">
                {this.state.error.message}
              </pre>
            </details>
          )}
        </div>
      );
    }

    return this.props.children;
  }
}

/** Resolved-proxy formats renderable by the image viewer. */
const IMAGE_FORMATS = new Set(['webp', 'png', 'jpg', 'jpeg', 'gif', 'avif', 'svg']);

/** Resolved-proxy formats renderable by the Babylon 3D viewer. */
const MODEL_FORMATS = new Set(['glb', 'gltf']);

/** Formats the audio player handles — a separated stem, an analysis master. */
const AUDIO_FORMATS = new Set(['wav', 'mp3', 'flac', 'm4a', 'aac', 'ogg', 'opus', 'wma']);

/** Formats the video player handles. */
const VIDEO_FORMATS = new Set(['mp4', 'mov', 'webm', 'mkv', 'm4v', 'avi']);

/** Caption/subtitle formats — rendered as plain text (the timed_text viewer). */
const TIMED_TEXT_FORMATS = new Set([
  'vtt',
  'srt',
  'ttml',
  'dfxp',
  'scc',
  'smi',
  'itt',
  'sbv',
  'lrc',
  'ass',
  'ssa',
  'sub',
]);

/**
 * Text-document formats — rendered by the text viewer, formatted by what the
 * proxy actually is (markdown formatted, JSON pretty-printed, CSV as a table;
 * html/xml shown as source). Registered by the backend default-text-pipeline.
 */
const TEXT_DOCUMENT_FORMATS = new Set([
  'txt',
  'text',
  'plain',
  'md',
  'markdown',
  'csv',
  'json',
  'jsonl',
  'ndjson',
  'html',
  'xml',
]);

/**
 * The viewer for a file the reader chose explicitly, keyed on the FILE's format.
 *
 * Deliberately not {@link effectivePlayerType}, which starts from the asset type and only
 * overrides it for `document`/`unknown`. That is right for a viewing proxy, whose job is to
 * represent the asset, and wrong here: the stems of an MP4 asset are WAVs, so following the
 * asset type would hand the video player an audio file and render a black rectangle.
 *
 * Falls back to the asset type when the format is unrecognised, which keeps an unusual but
 * playable proxy working rather than forcing it into the fallback viewer.
 */
function playerTypeForFormat(format: string, assetType: AssetType): AssetType {
  if (AUDIO_FORMATS.has(format)) return 'audio';
  if (VIDEO_FORMATS.has(format)) return 'video';
  if (IMAGE_FORMATS.has(format)) return 'image';
  if (MODEL_FORMATS.has(format)) return '3d';
  if (format === 'pdf') return 'pdf';
  if (TIMED_TEXT_FORMATS.has(format)) return 'timed_text';
  if (TEXT_DOCUMENT_FORMATS.has(format)) return 'text';
  return assetType;
}

/**
 * Pick the effective player type: normally the asset type, but `document`,
 * `project` and `unknown` assets play whatever their viewing_proxy actually
 * IS — a PDF-source document's proxy is a rendered webp preview (image
 * viewer), an office-source document's proxy is a converted PDF (pdf
 * viewer), and a Blender project's proxy is a converted GLB (Babylon 3D
 * viewer). This is also the gate that keeps non-Blender projects OUT of the
 * 3D viewer: a Premiere/AE/InDesign project has no pipeline and therefore no
 * GLB proxy, so it falls through to its own registry entry (fallback) instead
 * of handing Babylon an undefined URL and rendering a loader error.
 */
function effectivePlayerType(assetType: AssetType, proxyFormat: string): AssetType {
  if (assetType !== 'document' && assetType !== 'unknown' && assetType !== 'project') {
    return assetType;
  }
  if (IMAGE_FORMATS.has(proxyFormat)) return 'image';
  if (MODEL_FORMATS.has(proxyFormat)) return '3d';
  if (proxyFormat === 'pdf') return 'pdf';
  if (TIMED_TEXT_FORMATS.has(proxyFormat)) return 'timed_text';
  if (TEXT_DOCUMENT_FORMATS.has(proxyFormat)) return 'text';
  return assetType;
}

/**
 * PlayerContainer component
 */
export const PlayerContainer = memo(function PlayerContainer({
  asset,
  events,
  className,
  onControlsReady,
  matchSpan = null,
  startSeconds,
  embedded = false,
}: PlayerContainerProps) {
  const { t } = useI18n(['assets', 'common']);

  // A file the reader loaded from the Files panel wins over the asset's viewing proxy.
  // Both hooks are called unconditionally (rules of hooks); the selection's own query is
  // disabled when there is no selection, so the extra hook costs no request.
  const selection = usePlaybackSelection(asset.assetId);
  // The VideoStage's row under the player box, when the player is in one.
  const footerSlot = usePlayerFooterSlot();
  const { selectPlaybackFile, markPlayerSettled } = useAssetDetailActions();
  const { data: selectedCurrentUrl, isLoading: isSigningCurrent } = useSignedLocationUrl(
    selection?.versionId ? undefined : selection?.uri
  );
  // An older version is resolved by version: its bytes may sit under an earlier S3
  // object version of the same key, which only the Asset Service can sign.
  const { data: selectedVersionUrl, isLoading: isSigningVersion } = useVersionPlaybackUrl(
    selection?.versionId ? asset.assetId : undefined,
    selection?.purpose,
    selection?.representationId,
    selection?.versionId
  );
  const selectedUrl = selection?.versionId ? selectedVersionUrl : selectedCurrentUrl;
  const isSigningSelection = selection?.versionId ? isSigningVersion : isSigningCurrent;

  // Resolve the asset's viewing_proxy into a playable URL for players that read
  // `asset.url` directly (image, audio, pdf, 3d, code, fallback). The read now embeds the
  // managed viewing-proxy as `asset.url` (unsigned /media/proxy path, authorized by the
  // media-session cookie), so this hook is a FALLBACK: a falsy id means no request.
  //
  // It is gated off in two cases. When the read already handed back a URL — which is what
  // lets a playable asset open on a single read, with no POST /resolve and no POST
  // /media/sign-url. And when the reader has picked a file explicitly, because that URL is
  // signed separately below and the proxy would be resolved only to be discarded.
  //
  // A live-source asset has no file and no viewing proxy: it plays an HLS stream
  // through its own player, which resolves for itself.
  const liveSource = isLiveSourceAsset(asset) && !selection;
  const { data: playback, isLoading: isResolvingUrl } = useAssetPlayback(
    selection || asset.url || liveSource ? undefined : asset.assetId
  );
  const assetWithUrl = useMemo(() => {
    // `asset.url` (a caller-supplied URL) still wins over a resolve, but NOT over an
    // explicit selection: the reader asking for the vocals stem is a stronger signal than
    // whatever the asset was constructed with.
    if (selection) return { ...asset, url: selectedUrl || undefined };
    return asset.url ? asset : { ...asset, url: playback?.url || undefined };
  }, [asset, playback?.url, selection, selectedUrl]);

  const handleRetry = () => {
    // Force re-render by updating state in parent
    // This is handled by the error boundary reset
  };

  // Get the player component - this is intentionally done during render
  // because the component is determined by asset.type which is a prop.
  // This is a valid pattern for dynamic component selection.
  //
  // The proxy format normally comes from the on-demand resolve (`playback.format`),
  // but that call is gated OFF whenever the read already embedded `asset.url` (the
  // single-read fast path). In that case fall back to `asset.proxyFormat`, derived
  // from the same viewing-proxy representation as the embedded URL — without it a
  // `document`/`unknown` asset has no format to route on and drops to the fallback
  // viewer, so office (→ converted PDF) and PDF-source (→ rendered webp) documents
  // render nothing despite having a perfectly loadable proxy.
  const proxyFormat = playback?.format || asset.proxyFormat || '';
  const playerType = selection
    ? playerTypeForFormat(selection.format, asset.type)
    : effectivePlayerType(asset.type, proxyFormat);
  const PlayerComponent = PLAYER_REGISTRY[playerType] ?? getPlayerForAssetType(asset.type);

  // The page's background reads (relation and lane preload) wait for the player so they
  // do not compete with its start-up requests: settled when it reports ready, after
  // PLAYER_SETTLE_FALLBACK_MS at the latest, or at once for a viewer that never reports
  // ready (image, document, archive …). Only the Omakase players and the live-source
  // player report ready.
  const reportsReady = liveSource || playerType === 'video' || playerType === 'audio';
  useEffect(() => {
    // Embedded players are not the asset page's player: there is nothing to settle.
    if (embedded) return;
    if (!reportsReady) {
      markPlayerSettled(asset.assetId);
      return;
    }
    const timer = window.setTimeout(
      () => markPlayerSettled(asset.assetId),
      PLAYER_SETTLE_FALLBACK_MS
    );
    return () => window.clearTimeout(timer);
  }, [reportsReady, asset.assetId, markPlayerSettled, embedded]);
  const handleControlsReady = (controls: PlayerControls) => {
    if (!embedded) markPlayerSettled(asset.assetId);
    onControlsReady?.(controls);
  };

  // A reader who loaded a stem needs the way back, or the player is a one-way door: the
  // asset's own proxy is no longer reachable from any control on screen. Shown with the
  // player rather than in the Files panel because it describes what you are hearing NOW,
  // and the panel it was launched from may since have been scrolled, filtered or closed.
  // Under the player box (the VideoStage's footer row), or above the player in flow
  // elsewhere; never over the picture, where it sat on the player's own controls.
  const selectionBanner = selection ? (
    <div
      className="flex w-full shrink-0 items-center gap-2 px-3 py-1.5 surface-elevated-backdrop border-b border-border/60"
      data-testid="player-selected-file"
    >
      <span className="shrink-0 text-[10px] font-extrabold uppercase tracking-wide text-primary">
        {t('PLAYER.SELECTED_FILE.LABEL')}
      </span>
      <span className="min-w-0 flex-1 truncate text-xs text-text" title={selection.label}>
        {selection.label}
      </span>
      <Button
        variant="ghost"
        size="sm"
        onPress={() => selectPlaybackFile(null)}
        className="shrink-0 text-[11px]"
      >
        {t('PLAYER.SELECTED_FILE.BACK_TO_ASSET')}
      </Button>
    </div>
  ) : null;

  return (
    <div
      className={clsx(
        'relative flex w-full h-full flex-col overflow-hidden',
        !embedded && 'rounded-xl bg-surface border border-border',
        className
      )}
      style={{ maxHeight: '100%' }}
      role="region"
      aria-label={
        selection
          ? `${playerType} player for ${selection.label} of ${asset.name}`
          : `${playerType} player for ${asset.name}`
      }
    >
      {selectionBanner &&
        (footerSlot ? createPortal(selectionBanner, footerSlot) : selectionBanner)}
      <div className="relative min-h-0 w-full flex-1">
        <PlayerErrorBoundary assetName={asset.name} onRetry={handleRetry} t={t}>
          <Suspense fallback={<PlayerSkeleton />}>
            {liveSource && isGoneFromStore(asset.mediaTimeline) ? (
              // The store has deleted all of this media; the asset and its analysis stay.
              <div
                className="flex h-full flex-col items-center justify-center p-8 text-center"
                role="status"
                data-testid="live-source-gone"
              >
                <p className="mb-2 font-medium text-text">{t('LIVE_SOURCE.NO_LONGER_IN_STORE')}</p>
                <p className="max-w-md text-sm text-text-secondary">
                  {t('LIVE_SOURCE.NO_LONGER_IN_STORE_DESC')}
                </p>
              </div>
            ) : liveSource ? (
              <LiveSourcePlayer
                asset={asset}
                events={events}
                onControlsReady={handleControlsReady}
                matchSpan={matchSpan}
                startSeconds={startSeconds}
                embedded={embedded}
              />
            ) : (selection ? isSigningSelection : isResolvingUrl) && !assetWithUrl.url ? (
              <PlayerSkeleton />
            ) : (
              /* eslint-disable-next-line react-hooks/static-components -- PlayerComponent is dynamically selected based on asset.type prop */
              <PlayerComponent
                asset={assetWithUrl}
                events={events}
                onControlsReady={handleControlsReady}
                matchSpan={matchSpan}
                startSeconds={startSeconds}
                embedded={embedded}
              />
            )}
          </Suspense>
        </PlayerErrorBoundary>
      </div>
    </div>
  );
});
