/**
 * OmakaseAudioPlayer Component
 *
 * Audio player using the shared Omakase player engine (`@/shared/player`)
 * with the library's AUDIO chroming theme: a live waveform visualization
 * (`<omakase-audio-visualization>`, driven by real audio levels and tinted
 * with the active app theme's colors) plus the built-in audio control bar
 * (play, scrubber, time, volume, playback rate).
 *
 * @requirements 5.1, 5.2, 5.3, 5.4, 5.5
 */

import { useEffect, useMemo, useRef, useState } from 'react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { createPlayerTimeStore, useOmakasePlayer, type OmakaseThemeConfig } from '@/shared/player';
import { toOmakaseFileFormat } from '@/shared/player/fileFormat';
import { usePlayerSync } from '../../../hooks/usePlayerSync';
import { detailPlayerTimeStore } from '../../../store/detailPlayerTimeStore';
import type { PlayerProps } from '../../../types/player.types';

// Official Omakase Player stylesheet — REQUIRED for the chroming to render.
// It sizes `.omakase-media-theme` and styles the media-chrome control bars;
// without it the media-theme collapses to 0×0 and nothing displays.
import '@byomakase/omakase-player/dist/omakase-player.css';
// Local container constraints (fill the player panel — audio has no
// intrinsic video dimensions to derive a height from).
import './omakase-audio-player.css';

/** Detail view: FULL audio chroming with the complete audio control bar. */
const AUDIO_THEME_CONFIG: OmakaseThemeConfig = {
  controlBarVisibility: 'enabled',
  audioPlayerSize: 'full',
  audioControls: ['play', 'scrubber', 'time', 'volume', 'playbackRate'],
  playbackRates: [0.25, 0.5, 0.75, 1, 1.25, 1.5, 1.75, 2],
};

/**
 * OmakaseAudioPlayer component for audio playback
 */
export function OmakaseAudioPlayer({
  asset,
  events,
  onControlsReady,
  embedded = false,
}: PlayerProps) {
  const { t } = useI18n(['assets']);
  // Generate a stable unique ID for the player container
  const playerId = useMemo(() => `omakase-audio-player-${asset.assetId}`, [asset.assetId]);

  // Sync with store for persistence
  const { getStoredPosition, getStoredVolume, syncState, persistPosition } = usePlayerSync({
    assetId: asset.assetId,
    persistVolume: true,
    persistPosition: !embedded,
  });
  // Embedded: its own time store, so it never moves the asset page's lanes or transcript.
  const [ownTimeStore] = useState(createPlayerTimeStore);

  // Initialize Omakase player with the built-in AUDIO chroming.
  const { containerRef, controls, timeStore, isReady, isLoading, error } = useOmakasePlayer({
    url: asset.url ?? '',
    // The proxy's container (an MP3 from the default audio pipeline), told to the player
    // so it skips its format and channel-count probes of the media. See
    // `canSkipMetadataResolution` for the un-cancelled download those probes can become.
    fileFormat: toOmakaseFileFormat(asset.proxyFormat),
    initialVolume: getStoredVolume(),
    autoPlay: false,
    playerId,
    theme: 'audio',
    themeConfig: AUDIO_THEME_CONFIG,
    // Detail page components (transcript reader, lanes) follow playback
    // through the shared detail time store.
    timeStore: embedded ? ownTimeStore : detailPlayerTimeStore,
    events: {
      ...events,
      onTimeUpdate: (time) => {
        persistPosition(time);
        events?.onTimeUpdate?.(time);
      },
      onVolumeChange: (volume) => {
        syncState({ volume });
        events?.onVolumeChange?.(volume);
      },
      onPlay: () => {
        syncState({ playing: true });
        events?.onPlay?.();
      },
      onPause: () => {
        syncState({ playing: false });
        events?.onPause?.();
      },
    },
  });

  // Once ready: hand controls to the parent, publish duration, and resume
  // from the stored position (an effect — never a render-body side effect).
  //
  // The parent is notified on every ready TRANSITION, not once per asset. The
  // underlying player re-initializes whenever its media url changes, and a playback
  // url is a presigned CloudFront url: a background refetch of the asset hands back
  // a fresh signature for the same media, which tears the player down and builds a
  // new one. The parent holds the controls object and applies the `?t=` deep-link
  // seek through it, so it has to hear about the replacement — otherwise a moment
  // link opens at 0 whenever the signature refreshes after the first seek landed.
  //
  // Resume-from-stored-position stays once per asset (`readyHandledRef`): it is a
  // convenience for reopening an asset, and re-running it on a mid-session url
  // refresh would yank the listener away from where they actually are.
  const readyHandledRef = useRef(false);
  const prevIsReadyRef = useRef(false);
  useEffect(() => {
    if (isReady === prevIsReadyRef.current) return;
    prevIsReadyRef.current = isReady;
    if (!isReady) return;

    onControlsReady?.(controls);

    if (readyHandledRef.current) return;
    readyHandledRef.current = true;
    if (embedded) return;

    const duration = timeStore.getState().duration;
    syncState({ duration });
    const storedPosition = getStoredPosition();
    if (storedPosition > 0 && duration > 0 && storedPosition < duration - 5) {
      controls.seek(storedPosition);
    }
  }, [isReady, controls, onControlsReady, getStoredPosition, syncState, timeStore, embedded]);

  // Reset the ready latch when the asset changes.
  useEffect(() => {
    readyHandledRef.current = false;
  }, [asset.assetId]);

  if (error) {
    return (
      <div
        className={clsx(
          'flex flex-col items-center justify-center h-full p-8',
          'bg-status-error-bg'
        )}
      >
        <p className="text-status-error-text mb-2">{t('PLAYER.FAILED_TO_LOAD_AUDIO')}</p>
        <p className="text-sm text-text-secondary">{error}</p>
      </div>
    );
  }

  return (
    <div className="omakase-audio-player-shell relative w-full h-full flex flex-col rounded-b-xl overflow-hidden">
      <div className="flex-1 relative min-h-0 max-h-full overflow-hidden rounded-b-xl bg-black">
        {/* Loading overlay — absolute so it never interferes with the player DOM. */}
        {isLoading && (
          <div className="absolute inset-0 flex items-center justify-center z-10 pointer-events-none">
            <div className="w-12 h-12 border-4 border-overlay-light border-t-overlay-text rounded-full animate-spin" />
          </div>
        )}
        {/*
          Omakase Player container — MUST NOT have React children.
          The AUDIO chroming takes full control of this element's DOM and
          renders the audio background, waveform visualization, and control
          bars inside it.
        */}
        <div id={playerId} ref={containerRef} className="absolute inset-0 overflow-hidden" />
      </div>
    </div>
  );
}

export default OmakaseAudioPlayer;
