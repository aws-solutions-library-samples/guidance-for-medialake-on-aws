/**
 * TamsSourcePreview — plays a TAMS store Source before it is watched, to confirm it holds
 * the right content.
 *
 * The Omakase player loads the Source as TAMS from the media service's preview surface
 * (`media/tams/preview/{integrationId}/{sourceRef}/sources/{sourceRef}`), which reads the
 * store with the integration's credentials server-side; the player's requests carry the
 * viewer's token because they are API URLs, and the segment bytes come from the store's
 * presigned URLs, which carry none. The player does not resolve a relative URL, so the
 * path is resolved against the API base here, as the per-asset surface does; a
 * page-relative URL would miss the API and fail `isApiUrl`, so it would carry no token.
 * The window route says what plays: a live Source's
 * last hour as a sliding live window, a stopped one whole or its last hour on demand, and
 * the caption says which. Nothing is created: no asset, no watch.
 *
 * Callers render it only for a holder of `connectors:create` (the routes require it); a
 * refusal (a permission removed mid-session) shows the same failure as any other.
 */

import { useMemo } from 'react';
import { clsx } from 'clsx';
import { Eye } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Spinner } from '@/shared/components/ui/primitives';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { getApiBaseUrl } from '@/shared/api';
import { resolveApiUrl } from '@/shared/player/apiAuthentication';
import { useOmakasePlayer, type OmakaseThemeConfig } from '@/shared/player';
import { previewSourceUrl, usePreviewWindow } from '../../api/preview';
import { durationParts } from './sourceStats';
import { previewCaption, previewLoad } from './sourcePreview';

import '@byomakase/omakase-player/dist/omakase-player.css';

const THEME_CONFIG: OmakaseThemeConfig = {
  controlBarVisibility: 'enabled',
  playbackRates: [0.5, 1, 1.5, 2],
};

export interface TamsSourcePreviewProps {
  integrationId: string;
  sourceRef: string;
  /** Start playing at once (muted, so the browser allows it). */
  autoPlay?: boolean;
  /** `large` is the wizard's main panel; `normal` fits a dialog. */
  size?: 'normal' | 'large';
}

function PreviewPlayer({
  integrationId,
  sourceRef,
  autoPlay = false,
  size = 'normal',
}: TamsSourcePreviewProps) {
  const { t } = useI18n(['settings']);
  const previewWindow = usePreviewWindow(integrationId, sourceRef);
  const load = previewLoad(previewWindow.data);
  const caption = previewCaption(previewWindow.data);
  const playerId = useMemo(
    () => `omakase-preview-${sourceRef}`.replace(/[^A-Za-z0-9_-]/g, ''),
    [sourceRef]
  );
  const { containerRef, isLoading, isReady, state, error } = useOmakasePlayer({
    url: load
      ? resolveApiUrl(previewSourceUrl(integrationId, sourceRef), getApiBaseUrl() ?? '/v1')
      : '',
    tams: load ?? undefined,
    playerId,
    theme: 'default',
    themeConfig: THEME_CONFIG,
    autoPlay,
    initialMuted: autoPlay,
  });

  const duration = (seconds: number) => {
    const { value, unit } = durationParts(seconds);
    return t(`CONNECTORS.SOURCES.DURATION.${unit}`, { value });
  };
  // Only an error before the media became playable fails the preview. Omakase also
  // reports errors it recovers from while it plays (e.g. "Cannot resolve frames
  // separator" for a Flow without essence_parameters), and telling the viewer the
  // preview failed while it plays defeats the point of the preview.
  const playable = isReady || Boolean(state?.playing) || (state?.duration ?? 0) > 0;
  const failed = previewWindow.isError || (Boolean(error) && !playable);
  const undescribed = Boolean(previewWindow.data?.unplayable);
  const nothing = !previewWindow.isLoading && !previewWindow.isError && !load && !undescribed;

  return (
    <div className="flex flex-col gap-2" data-testid="tams-source-preview">
      <div
        className={clsx(
          'relative w-full overflow-hidden rounded-xl bg-black',
          size === 'large' ? 'aspect-video min-h-72' : 'aspect-video'
        )}
      >
        {failed ? (
          <div className="absolute inset-0 z-10 flex items-center justify-center p-6">
            <p
              className="text-center text-sm text-danger"
              role="alert"
              data-testid="preview-failed"
            >
              {t('CONNECTORS.SOURCES.PREVIEW_FAILED')}
            </p>
          </div>
        ) : undescribed ? (
          <div className="absolute inset-0 z-10 flex items-center justify-center p-6">
            <p className="text-center text-sm text-white/80" data-testid="preview-undescribed">
              {t('CONNECTORS.SOURCES.PREVIEW_UNDESCRIBED')}
            </p>
          </div>
        ) : nothing ? (
          <div className="absolute inset-0 z-10 flex items-center justify-center p-6">
            <p className="text-center text-sm text-white/80" data-testid="preview-nothing">
              {t('CONNECTORS.SOURCES.PREVIEW_NOTHING')}
            </p>
          </div>
        ) : (
          (previewWindow.isLoading || isLoading) && (
            <div className="pointer-events-none absolute inset-0 z-10 flex items-center justify-center">
              <Spinner />
            </div>
          )
        )}
        {/* Omakase owns this element's DOM: no React children. */}
        <div id={playerId} ref={containerRef} className="absolute inset-0 overflow-hidden" />
      </div>
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-text-secondary">
        {caption && !failed && (
          <span data-testid="preview-caption">
            {caption.kind === 'live' &&
              t('CONNECTORS.SOURCES.PREVIEW_LIVE', { duration: duration(caption.seconds) })}
            {caption.kind === 'whole' &&
              t('CONNECTORS.SOURCES.PREVIEW_WHOLE', { duration: duration(caption.seconds) })}
            {caption.kind === 'last' &&
              t('CONNECTORS.SOURCES.PREVIEW_LAST', {
                duration: duration(caption.seconds),
                total: duration(caption.totalSeconds),
              })}
          </span>
        )}
        <span className="flex items-center gap-1">
          <Eye className="h-3 w-3" aria-hidden="true" />
          {t('CONNECTORS.SOURCES.PREVIEW_NO_ASSET')}
        </span>
      </div>
    </div>
  );
}

/** The preview player behind its own error boundary. */
export function TamsSourcePreview(props: TamsSourcePreviewProps) {
  return (
    <FeatureErrorBoundary feature="TamsSourcePreview">
      {/* Keyed by Source: another Source is another player and another load. */}
      <PreviewPlayer key={`${props.integrationId}:${props.sourceRef}`} {...props} />
    </FeatureErrorBoundary>
  );
}
