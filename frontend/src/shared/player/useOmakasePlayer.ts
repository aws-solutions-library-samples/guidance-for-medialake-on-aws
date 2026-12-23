/**
 * Wraps `@byomakase/omakase-player` v1.1 and exposes { state, controls, timeStore,
 * isReady, isLoading, error }. Every player in the app mounts through it.
 *
 * The player is rebuilt only when `playerId` or `theme` change, or when `url` goes from
 * absent to present. A `url` CHANGE swaps the source in place — presigned URLs refresh
 * routinely, and rebuilding would lose the viewer's position for nothing. `themeConfig`,
 * `watermark` and `thumbnailVttUrl` apply live; `initialVolume`, `initialPlaybackRate`,
 * `autoPlay` and `frameRate` are read once at init.
 *
 * `currentTime` and `duration` go to a per-instance Zustand store (`timeStore`), not
 * React state, so playback ticks re-render nothing.
 *
 * Library shape: flat constructor config (`playerHtmlElementId`, `chromingTheme`,
 * `chromingThemeConfig`); `loadMainMedia(url)` returns a cold Observable that must be
 * subscribed; controls on `player.player.*`, volume on `player.player.audio.*`, events
 * on `onEvent$`, UI through `player.chroming.*`.
 */

import { useRef, useEffect, useLayoutEffect, useCallback, useState } from 'react';
import { isSignedMediaSrc, whenMediaSessionReady } from '@/shared/api/mediaSession';
import { logger } from '@/utils/logger';
import type { OmakaseFileFormat } from './fileFormat';
import { canSkipMetadataResolution } from './fileFormat';
import { apiAuthentication, primeApiToken } from './apiAuthentication';
import type {
  PlayerState,
  PlayerEvents,
  PlayerControls,
  OmakaseTheme,
  OmakaseThemeConfig,
  ControlBarVisibility,
} from './types';
import { createPlayerTimeStore, type PlayerTimeStore } from './playerTimeStore';
import { hardDestroyPlayer } from './playerTeardown';
import { isSameMedia, playbackIdentity } from './playbackIdentity';
import { createMarkerBarHost, type MarkerBarPlayer } from './markerBarHost';
import { createControlBarHost, type ControlBarHost } from './controlBarHost';
import { installMarkerSelectionStyles } from './markerSelectionStyles';
import {
  createFocusScopedShortcuts,
  installOmakaseShortcuts,
  retargetSkipButtons,
} from './inPlayerControls';
import type { MarkerBarHost } from './MarkerBarRegistry';

// Re-export types for convenience
export type { PlayerState, PlayerEvents, PlayerControls, OmakaseTheme, OmakaseThemeConfig };

interface OmakaseSubscription {
  unsubscribe: () => void;
}

/** Cold Observable returned by v1.x control/load methods. */
interface OmakaseObservable<T = unknown> {
  subscribe: (observer: {
    next?: (v: T) => void;
    error?: (e: unknown) => void;
  }) => OmakaseSubscription;
}

interface OmakaseTrack {
  id: string;
}

/** One signed WebVTT sidecar attached to the current main media. */
export interface OmakaseCaptionTrack {
  url: string;
  language: string;
  label: string;
  default: true;
}

export type OmakaseCaptionState = 'unavailable' | 'loading' | 'visible' | 'hidden';

/**
 * Minimal typed surface of the v1.x OmakasePlayer we use. The library's real
 * types are heavily generic (RxJS); we type only what we call.
 */
interface OmakaseV1Player {
  loadMainMedia: (
    url: string,
    options?: Record<string, unknown>
  ) => OmakaseObservable<{ duration?: number; tamsMetadata?: { mediaStartTime?: number } }>;
  player: {
    onEvent$: OmakaseObservable<{ type: string; data?: Record<string, unknown> }>;
    play: () => OmakaseObservable;
    pause: () => OmakaseObservable;
    seekTo: (seconds: number) => OmakaseObservable;
    seekFromCurrentTime: (value: number, format?: string) => OmakaseObservable;
    setPlaybackRate: (rate: number) => OmakaseObservable;
    toggleFullScreen: () => OmakaseObservable;
    isFullScreen: () => boolean;
    getCurrentTime: () => number;
    getDuration: () => number;
    /**
     * Releases the current main media while KEEPING the player shell reusable.
     * This is the supported way to replace a source — `destroy()` is only for
     * permanent teardown. Lives on `player.player`, NOT on the root API.
     */
    unloadMainMedia: () => OmakaseObservable<void>;
    /**
     * A GETTER, not a method — `player.player.isMainMediaLoaded`, no parens.
     * Guards the unload (unloading nothing throws) and asserts the release.
     */
    readonly isMainMediaLoaded: boolean;
    loadSidecarTrack: (
      url: string,
      options: {
        trackType: unknown;
        args: {
          label: string;
          kind: 'captions';
          srclang: string;
          default: true;
        };
      }
    ) => OmakaseObservable<OmakaseTrack>;
    removeSidecarTrack: (trackId: string) => OmakaseObservable<void>;
    /** Remove every registered or in-flight sidecar before releasing main media. */
    removeAllSidecarTracks: () => OmakaseObservable<void>;
    text: {
      switchTrack: (trackId: string, show: boolean) => OmakaseObservable<void>;
      show: () => OmakaseObservable<void>;
      hide: () => OmakaseObservable<void>;
      readonly shown: boolean;
    };
    audio: {
      onEvent$: OmakaseObservable<{ type: string; data?: Record<string, unknown> }>;
      volume: number;
      muted: boolean;
      setVolume: (volume: number) => OmakaseObservable;
      setMuted: (muted: boolean) => OmakaseObservable;
      toggleMuted: () => OmakaseObservable;
    };
  };
  chroming: {
    setThemeConfig: (themeConfig: Record<string, unknown>) => OmakaseObservable;
    setWatermark: (watermark: string | undefined) => OmakaseObservable;
    setFloatingTimeVisible: (visible: boolean, isInteractive?: boolean) => OmakaseObservable;
    /** A DOM element from the chroming template, by CSS selector (documented ChromingApi). */
    getPlayerChromingElement: (querySelector: string) => Element | undefined;
    /** Set (URL) or clear (undefined) the progress-bar hover thumbnail track (WebVTT). */
    setThumbnailTrack: (
      urlOrEmpty: string | undefined,
      options?: { trackType: 'THUMBNAIL_TRACK'; fileFormatType: 'VTT' }
    ) => OmakaseObservable<void>;
    /**
     * Create a marker bar from an ALREADY-REGISTERED track, resolving to the
     * bar's id.
     *
     * This overload — not the `(url | Source, …)` one that returns a handler
     * directly — is what keeps marker bars entirely in memory: no fetch, and no
     * `Blob` whose `revokeObjectURL` could be missed on a superseded source.
     * `getMarkerBar` turns the returned id into the handler.
     */
    addMarkerBar: (
      trackId: string,
      destination: string,
      config?: { id?: string; visible?: boolean }
    ) => OmakaseObservable<string>;
    /** Resolve a bar id to its handler; `undefined` once the bar is gone. */
    getMarkerBar: (barId: string) => OmakaseMarkerBarHandler | undefined;
  };
  /** Track registry. `add` takes a pre-constructed instance — no source needed. */
  track: {
    add: (track: unknown) => { id: string };
    delete: (id: string) => boolean;
  };
  destroy: () => void;
}

/** The marker-bar handler surface the registry adapter drives. */
interface OmakaseMarkerBarHandler {
  onEvent$: OmakaseObservable<{ type: string; data?: Record<string, unknown> }>;
  setVisibility: (visible: boolean) => OmakaseObservable<void>;
  removeTrack: (trackId: string) => OmakaseObservable<void>;
}

/** The dynamically-imported omakase module (typed loosely — enums only). */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type OmakaseModule = any;

export interface UseOmakasePlayerOptions {
  /** URL of the media to play. */
  url: string;
  /** Initial volume (0-1). Init-time only — changes do not reload media. */
  initialVolume?: number;
  /**
   * Start with audio muted (init-time only). Prefer this over
   * `initialVolume: 0` for silent previews: volume stays at a usable level,
   * so the chroming's unmute control produces sound immediately.
   */
  initialMuted?: boolean;
  /** Initial playback rate. Init-time only. */
  initialPlaybackRate?: number;
  /** Auto-play on load. Init-time only. */
  autoPlay?: boolean;
  /** Player container element ID. */
  playerId?: string;
  /** Event handlers. */
  events?: Partial<PlayerEvents>;
  /** Player theme — 'chromeless' for custom controls, 'default'/'omakase' for built-in. */
  theme?: OmakaseTheme;
  /** Theme configuration (used with 'default'/'omakase' themes). Applied live. */
  themeConfig?: OmakaseThemeConfig;
  /** Watermark text to display on video. Applied live. */
  watermark?: string;
  /**
   * WebVTT thumbnail track URL for progress-bar hover scrub previews
   * (themed chromings only — chromeless has no built-in progress bar).
   * Applied live via `chroming.setThumbnailTrack`. The VTT's relative cue
   * URLs resolve against the track's own URL, so frames must be served
   * from the same location as the VTT.
   */
  thumbnailVttUrl?: string;
  /** Signed WebVTT caption sidecar for the current media. Applied live after main-media load. */
  caption?: OmakaseCaptionTrack;
  /**
   * Media frame rate (number or `"num/den"` string). Supplied to
   * `loadMainMedia` so the player can render frame-accurate timecode and
   * frame stepping. Without it, timecode falls back to an unformatted value.
   */
  frameRate?: number | string;
  /**
   * The source's file format, when the caller already knows it — from the asset
   * resolver's reported `format`, mapped through `toOmakaseFileFormat`.
   *
   * Passed to `loadMainMedia` as `fileFormatType`, which the library documents as
   * overriding its own auto-detection. Worth supplying whenever it is known, because
   * detection is three fallible probes (URL extension, a `HEAD` request, a metadata
   * read) and a source whose format resolves to NOTHING renders as a black player —
   * `.mp4` is ambiguous between video and audio on extension alone, so the cookie-gated
   * HEAD request is load-bearing when this is absent. Read once per load, like
   * `frameRate`.
   */
  fileFormat?: OmakaseFileFormat;
  /**
   * A still to show over the video until it first plays — the native `<video poster>`, so a
   * reader sees a real picture instead of black while the source buffers, and a representative
   * frame (not a slate) while it sits paused.
   *
   * Passed to `loadMainMedia` as `poster`, and ALSO applied to the live element when it
   * arrives after the load began (the usual order: the frame is looked up in parallel with the
   * media resolving). Applied only while nothing has played — never replacing a frame the
   * viewer has already moved to.
   */
  poster?: string;
  /**
   * Show the chroming's built-in floating time readout (themed chromings
   * only). Interactive: clicking it opens timecode-edit seeking.
   * @default true for 'default'/'omakase' themes
   */
  floatingTime?: boolean;
  /**
   * External time store to publish `currentTime`/`duration` into instead of a
   * hook-owned one — lets a feature share one store across its player and the
   * components that follow playback (e.g. the asset-detail transcript reader).
   * Init-time only.
   */
  timeStore?: PlayerTimeStore;
  /**
   * Turn on Omakase's own keyboard shortcuts for this player (themed chromings, library
   * 1.3+). The in-player chroming has none, so they come from a hidden standalone
   * `ControlBar`; see `inPlayerControls`. Document-wide while the player exists, so a
   * page that enables this should leave the player's keys alone. `'focus'` binds them
   * only while the viewer is working in this player (a press or focus inside it), for
   * surfaces that show several players at once. Applies to the `default`, `omakase` and
   * `stamp` themes (the shortcut bar is hidden, so it does not depend on the visible
   * chroming). Init-time only.
   * @default false
   */
  keyboardShortcuts?: boolean | 'focus';
  /**
   * Called immediately before the outgoing media is released, and again before
   * the player is destroyed.
   *
   * This exists so marker-bar teardown can be ORDERED, not merely scheduled. The
   * bars live on the player's chroming and their tracks on its track registry, so
   * releasing the media without dropping them first leaves subscriptions attached
   * to tracks whose media is gone — one leaked subscription per source switch,
   * which is precisely how v1 leaked.
   *
   * A consumer effect keyed on the host cannot do this: the host does not change
   * on a source switch, because the PLAYER does not change. Only the hook knows
   * when the media is about to go, so only the hook can invoke the teardown at
   * the right moment.
   *
   * Must be cheap and synchronous — it runs on the critical path of a source
   * swap. Errors are caught and logged rather than aborting the swap.
   */
  onMediaWillRelease?: () => void;
  /**
   * Load `url` as TAMS (`MainMediaType.TAMS`): `url` names a TAMS source or flow on the
   * API (`media/tams/{assetId}/sources/{ref}`, resolved to an absolute URL), and
   * `timerange` / `duration` choose what plays — a closed range is on demand, an
   * open-ended one start-over live, a `duration` alone a sliding live window. Requests
   * to the API carry the viewer's token (`apiAuthentication`). Read per load; a change
   * of range reloads the media.
   */
  tams?: TamsLoad;
}

/** What a TAMS load plays (Omakase's `TamsMainMediaLoadOptions`, the part we use). */
export interface TamsLoad {
  /** TAMS notation, e.g. `[1761200000:0_1761203600:0)` or `[1761200000:0_`. */
  timerange?: string;
  /** Seconds of a sliding live window; ignored with `timerange`. */
  duration?: number;
}

export interface UseOmakasePlayerReturn {
  containerRef: React.RefObject<HTMLDivElement | null>;
  state: PlayerState;
  controls: PlayerControls;
  /**
   * Per-instance store carrying the ticking `currentTime` (+ `duration`).
   * Subscribe in leaf display components via `usePlayerCurrentTime`, or read
   * imperatively via `timeStore.getState().currentTime`.
   */
  timeStore: PlayerTimeStore;
  isReady: boolean;
  isLoading: boolean;
  error: string | null;
  /** Availability and visibility of the configured WebVTT sidecar. */
  captionState: OmakaseCaptionState;
  /** Show or hide the loaded caption track. No-op until the sidecar is available. */
  setCaptionVisible: (visible: boolean) => void;
  /**
   * Port for driving marker bars on this player, or `null` before the player
   * exists.
   *
   * Handed out rather than letting a consumer reach for the player instance,
   * because everything here is in-memory by construction: `createTrack` builds a
   * `MarkerTrack` and registers it, and `createBar` references that registered
   * track through a `TrackSource`, which the library resolves from its own track
   * repository. No URL, no fetch, no `Blob` to revoke.
   *
   * Identity is stable for the life of one player instance, so a consumer effect
   * keyed on it runs once per player — NOT once per source. Source-scoped teardown
   * is {@link UseOmakasePlayerOptions.onMediaWillRelease}.
   */
  markerBarHost: MarkerBarHost | null;
  /**
   * The same port over the theme's own scrubber (`ChromingTrackDestination.PROGRESS_BAR`):
   * one bar, drawn inside Omakase's `<omakase-time-range>`, not over the picture. `null`
   * before the player exists. Same lifetime as {@link markerBarHost}.
   */
  progressBarHost: MarkerBarHost | null;
  /**
   * For a TAMS load, the flow time in seconds that media time 0 maps to (Omakase's
   * `tamsMetadata.mediaStartTime`); `null` for any other media or before it loads.
   * Flow time minus this is the player's time.
   */
  tamsMediaStartTime: number | null;
  /**
   * Changes each time a main media load completes, including an in-place reload of the
   * same source (a live hour closing, a presigned URL refresh). Key media-scoped work such
   * as chroming marker bars on it, because Omakase clears them on every load
   * (`clearMarkerTracks` and the time range's `removeAllMarkers`). 0 before the first load.
   */
  mediaLoadId: number;
  /**
   * Builds standalone Omakase control bars for this player (controls rendered outside
   * the picture, with their own marker bars), or `null` before the player exists or for a
   * theme without one (`chromeless`, `stamp`). Every bar is destroyed before the player.
   */
  controlBarHost: ControlBarHost | null;
}

const initialState: PlayerState = {
  playing: false,
  duration: 0,
  volume: 1,
  muted: false,
  playbackRate: 1,
  fullscreen: false,
  error: null,
  buffering: false,
  buffered: 0,
};

/** The playback rates every player offers unless its theme config names others. */
export const DEFAULT_PLAYBACK_RATES = [0.25, 0.5, 0.75, 1, 1.25, 1.5, 1.75, 2];

/**
 * Memoized module loader + eager preloader.
 *
 * The omakase bundle is large (~1 MB gzip). `import()` results are cached by
 * the runtime, but the FIRST player to mount pays the full fetch+parse cost —
 * on a grid page that lands right in the middle of first paint. Exposing the
 * promise lets renderers warm the module during idle time (while posters are
 * still showing), so by the time a card scrolls into view the module is
 * already parsed.
 */
let omakaseModulePromise: Promise<OmakaseModule> | null = null;

function loadOmakaseModule(): Promise<OmakaseModule> {
  omakaseModulePromise ??= Promise.all([
    import('@byomakase/omakase-player'),
    // Chroming stylesheet — the media-theme collapses to 0×0 without it.
    // Best-effort: the player still functions if the stylesheet fails.
    import('@byomakase/omakase-player/dist/omakase-player.css').catch(() => undefined),
  ]).then(([mod]) => mod);
  return omakaseModulePromise;
}

/**
 * Warm the omakase player module (JS + CSS) ahead of first use. Safe to call
 * any number of times; the load happens once. Card renderers call this while
 * showing posters so the first in-view player skips the bundle wait.
 */
export function preloadOmakasePlayer(): void {
  loadOmakaseModule().catch(() => {
    // Reset so a later real init can retry the import.
    omakaseModulePromise = null;
  });
}

/**
 * Constructor serialization queue.
 *
 * OmakasePlayer construction is heavy (Konva canvases + chroming web
 * components + event wiring). When a grid page mounts, every visible card's
 * IntersectionObserver fires in the same frame — constructing N players
 * synchronously blocks the main thread for the whole batch. Serializing
 * constructors one per task keeps the page interactive while players pop in
 * one by one.
 */
let initChain: Promise<void> = Promise.resolve();

function yieldToMain(): Promise<void> {
  const scheduler = (globalThis as { scheduler?: { yield?: () => Promise<void> } }).scheduler;
  if (scheduler?.yield) return scheduler.yield();
  return new Promise((resolve) => setTimeout(resolve, 0));
}

/**
 * Run `task` (a player constructor + wiring) after all previously queued
 * constructions, yielding to the main thread between each.
 */
function enqueueInit<T>(task: () => T): Promise<T> {
  const result = initChain.then(async () => {
    await yieldToMain();
    return task();
  });
  // Keep the chain alive regardless of individual task failures.
  initChain = result.then(
    () => undefined,
    () => undefined
  );
  return result;
}

/**
 * Map our theme config onto the v1.x `DefaultThemeConfig` shape. Used at init
 * and for live `chroming.setThemeConfig` updates.
 */
function buildDefaultThemeConfig(
  omakase: OmakaseModule,
  themeConfig: OmakaseThemeConfig | undefined
): Record<string, unknown> {
  const visibilityMap: Record<ControlBarVisibility, unknown> = {
    enabled: omakase.ControlBarVisibility.ENABLED,
    disabled: omakase.ControlBarVisibility.DISABLED,
    'fullscreen-only': omakase.ControlBarVisibility.FULLSCREEN_ONLY,
  };
  const dtc = omakase.DefaultThemeControl;
  return {
    controlBarVisibility:
      visibilityMap[themeConfig?.controlBarVisibility ?? 'enabled'] ??
      omakase.ControlBarVisibility.ENABLED,
    // Control bar: SCRUBBER is the progress bar; TEXT_TOGGLE is Omakase's
    // native caption visibility control; TIME_TOGGLE is the timecode toggle.
    // NOTE: the top-left timecode is *burned into the proxy video pixels* by
    // MediaConvert (an encoder BITC), not a player overlay, so it can't be
    // toggled here — it's a pipeline/MediaConvert job setting. The always-on
    // current/duration readout is the chroming's floating time
    // (setFloatingTimeVisible).
    //
    // With `skipSeconds` the bar also gets the theme's transport row: frame back / forward
    // beside play, and the ten-frame buttons outside them, retargeted to N-second skips
    // once the chroming exists (`retargetSkipButtons`).
    //
    // FULLSCREEN_TOGGLE is the library's name; `DefaultThemeControl.FULLSCREEN` does not
    // exist, and passing it (undefined) left the fullscreen button hidden.
    controlBar: [
      dtc.PLAY,
      dtc.SCRUBBER,
      dtc.TIME_TOGGLE,
      dtc.VOLUME,
      dtc.TEXT_TOGGLE,
      dtc.PLAYBACK_RATE,
      dtc.FULLSCREEN_TOGGLE,
      ...(themeConfig?.skipSeconds
        ? [dtc.FRAME_BACKWARD, dtc.FRAME_FORWARD, dtc.TEN_FRAMES_BACKWARD, dtc.TEN_FRAMES_FORWARD]
        : []),
    ],
    timeFormat:
      themeConfig?.timeDisplay === 'elapsed'
        ? omakase.ChromingTimeFormat.MEDIA_TIME
        : omakase.ChromingTimeFormat.TIMECODE,
    playbackRates: themeConfig?.playbackRates ?? DEFAULT_PLAYBACK_RATES,
  };
}

/**
 * Resolve a CSS custom property to a hex color, with a fallback. The audio
 * visualization takes literal hex strings (SVG attributes on a web
 * component), so `var(...)` references don't work there — we read the app
 * theme's current values off the document root instead.
 */
function cssVarHex(name: string, fallback: string): string {
  if (typeof document === 'undefined') return fallback;
  const value = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return /^#[0-9a-fA-F]{3,8}$/.test(value) ? value : fallback;
}

/** Audio control bar defaults: everything the audio chroming offers sans track selector/router. */
const DEFAULT_AUDIO_CONTROLS: NonNullable<OmakaseThemeConfig['audioControls']> = [
  'play',
  'scrubber',
  'time',
  'volume',
  'playbackRate',
];

/**
 * Map our theme config onto the v1.x `AudioThemeConfig` shape (audio
 * chroming): live waveform visualization tinted with the active app theme's
 * colors, an audio control bar, and FULL/COMPACT sizing.
 */
function buildAudioThemeConfig(
  omakase: OmakaseModule,
  themeConfig: OmakaseThemeConfig | undefined
): Record<string, unknown> {
  const visibilityMap: Record<ControlBarVisibility, unknown> = {
    enabled: omakase.ControlBarVisibility.ENABLED,
    disabled: omakase.ControlBarVisibility.DISABLED,
    'fullscreen-only': omakase.ControlBarVisibility.ENABLED,
  };
  const atc = omakase.AudioThemeControl;
  const controlMap: Record<string, unknown> = {
    play: atc.PLAY,
    scrubber: atc.SCRUBBER,
    time: atc.TIME,
    volume: atc.VOLUME,
    playbackRate: atc.PLAYBACK_RATE,
  };
  const floatingControlMap: Record<string, unknown> = {
    playbackControls: omakase.AudioThemeFloatingControl.PLAYBACK_CONTROLS,
    helpMenu: omakase.AudioThemeFloatingControl.HELP_MENU,
  };
  const primary = cssVarHex('--color-primary', '#0066cc');
  const accent = cssVarHex('--color-accent', '#ff6600');
  const secondary = cssVarHex('--color-secondary', '#004499');
  return {
    controlBarVisibility:
      visibilityMap[themeConfig?.controlBarVisibility ?? 'enabled'] ??
      omakase.ControlBarVisibility.ENABLED,
    controlBar: (themeConfig?.audioControls ?? DEFAULT_AUDIO_CONTROLS).map(
      (name) => controlMap[name]
    ),
    playerSize:
      themeConfig?.audioPlayerSize === 'compact'
        ? omakase.AudioPlayerSize.COMPACT
        : omakase.AudioPlayerSize.FULL,
    // The floating help menu is noise in our UI; keep the floating playback
    // controls (big play/pause overlay) unless the consumer opts out to draw
    // its own overlay.
    floatingControls: (themeConfig?.audioFloatingControls ?? ['playbackControls']).map(
      (name) => floatingControlMap[name]
    ),
    alwaysOnFloatingControls: [],
    visualization: omakase.AudioVisualization.ENABLED,
    visualizationConfig: {
      strokeColor: primary,
      fillColors: [primary, accent, secondary, primary],
    },
    // mm:ss reads better than a frame-accurate timecode for audio.
    timeFormat: omakase.ChromingTimeFormat.MEDIA_TIME,
    timeInteractive: true,
    playbackRates: themeConfig?.playbackRates ?? DEFAULT_PLAYBACK_RATES,
  };
}

/**
 * Map our theme config onto the v1.x `StampThemeConfig` shape. Only the
 * fit/fill scale is tunable — everything else keeps the library's stamp
 * defaults (floating play/mute controls, progress bar).
 */
function buildStampThemeConfig(
  omakase: OmakaseModule,
  themeConfig: OmakaseThemeConfig | undefined
): Record<string, unknown> {
  return {
    stampScale:
      themeConfig?.stampScale === 'fill'
        ? omakase.StampThemeScale.FILL
        : omakase.StampThemeScale.FIT,
  };
}

/**
 * Hook for managing a shared Omakase Player v1.x instance.
 */
export function useOmakasePlayer({
  url,
  initialVolume = 1,
  initialMuted = false,
  initialPlaybackRate = 1,
  autoPlay = false,
  playerId = 'omakase-player',
  events,
  theme = 'chromeless',
  themeConfig,
  watermark,
  thumbnailVttUrl,
  caption,
  frameRate,
  fileFormat,
  poster,
  floatingTime = true,
  keyboardShortcuts = false,
  timeStore: externalTimeStore,
  onMediaWillRelease,
  tams,
}: UseOmakasePlayerOptions): UseOmakasePlayerReturn {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const playerRef = useRef<OmakaseV1Player | null>(null);
  /** Removes the injected marker-selection stylesheet when this player goes away. */
  const selectionStylesCleanupRef = useRef<(() => void) | null>(null);
  /** Tears down the shortcut-only control bar; runs before the player is destroyed. */
  const shortcutsCleanupRef = useRef<(() => void) | null>(null);

  /** `url` is truthy — see the init effect for why this, and not `url`, gates construction. */
  const hasUrl = !!url;

  /**
   * Bumped once per constructed player instance, to hand off to the media
   * effect. Construction is async (dynamic import + the serialized init queue),
   * so that effect cannot just read `playerRef` on its first run.
   */
  const [playerEpoch, setPlayerEpoch] = useState(0);

  /**
   * Generation counter for MEDIA loads.
   *
   * The init effect's `mounted` flag is per-effect-run, which is enough while
   * every source change rebuilds the player. Once the player is REUSED across
   * sources, two loads can be in flight against the same live instance and
   * `mounted` cannot distinguish a superseded callback from the current one.
   * Every async media callback re-checks this instead.
   */
  /**
   * Marker-bar port for the current player, or null when there is none.
   *
   * State rather than a ref so a consumer effect can key on it: it must run when a
   * player appears. Identity is stable for one player instance, so that effect
   * runs once per PLAYER, not once per source — source-scoped teardown is
   * `onMediaWillRelease`.
   */
  const [markerBarHost, setMarkerBarHost] = useState<MarkerBarHost | null>(null);
  const [progressBarHost, setProgressBarHost] = useState<MarkerBarHost | null>(null);
  const [controlBarHost, setControlBarHost] = useState<ControlBarHost | null>(null);
  const controlBarHostRef = useRef<ControlBarHost | null>(null);

  const mediaGenerationRef = useRef(0);
  /**
   * Latest release callback, held in a ref.
   *
   * Read through a ref rather than listed as an effect dependency on purpose: a
   * caller passing an inline arrow would otherwise change identity every render
   * and re-run the MEDIA effect, which unloads and reloads the source. A teardown
   * hook that causes reloads is worse than no hook.
   */
  const onMediaWillReleaseRef = useRef(onMediaWillRelease);
  // Synced in an effect, never assigned during render: React Compiler is enabled
  // and a render-phase ref mutation is exactly what it forbids.
  useEffect(() => {
    onMediaWillReleaseRef.current = onMediaWillRelease;
  }, [onMediaWillRelease]);

  /** Invoke the release hook without letting it break a source swap. */
  const releaseMediaScopedResources = useCallback(() => {
    try {
      onMediaWillReleaseRef.current?.();
    } catch (err) {
      logger.warn('[useOmakasePlayer] onMediaWillRelease threw', {
        error: err instanceof Error ? err.message : String(err),
      });
    }
  }, []);
  const omakaseModRef = useRef<OmakaseModule | null>(null);
  const subscriptionsRef = useRef<OmakaseSubscription[]>([]);
  /**
   * Teardown closure for the CURRENT player, published by the init effect and
   * invoked by the layout effect below. See that effect for why teardown must
   * not live in the (passive) init effect's cleanup.
   */
  const teardownRef = useRef<(() => void) | null>(null);

  // Per-instance high-frequency time store (see module docs). An
  // external store (init-time option) takes precedence so features can share
  // one store between the player and playback-following components.
  const [timeStore] = useState<PlayerTimeStore>(() => externalTimeStore ?? createPlayerTimeStore());

  const [state, setState] = useState<PlayerState>({
    ...initialState,
    volume: initialVolume,
    muted: initialMuted,
    playbackRate: initialPlaybackRate,
  });
  const [isReady, setIsReady] = useState(false);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // Track the actual playing state in a ref so imperative controls
  // (togglePlay, shuttle) never act on stale React state.
  const playingRef = useRef(false);

  // Init-time / live-update values are read through refs so changing them
  // never re-runs the init effect (no teardown/rebuild churn).
  const eventsRef = useRef(events);
  const initialVolumeRef = useRef(initialVolume);
  const initialMutedRef = useRef(initialMuted);
  const initialPlaybackRateRef = useRef(initialPlaybackRate);
  const autoPlayRef = useRef(autoPlay);
  const frameRateRef = useRef(frameRate);
  const fileFormatRef = useRef(fileFormat);
  const posterRef = useRef(poster);
  const themeConfigRef = useRef(themeConfig);
  const watermarkRef = useRef(watermark);
  const floatingTimeRef = useRef(floatingTime);
  const tamsRef = useRef(tams);
  const [tamsMediaStartTime, setTamsMediaStartTime] = useState<number | null>(null);
  const [mediaLoadId, setMediaLoadId] = useState(0);
  // A TAMS load reloads when its range changes even though its URL (the source) does not.
  const tamsKey = tams ? JSON.stringify([tams.timerange ?? null, tams.duration ?? null]) : null;
  /** Init-time only, like `floatingTime`: read when a player is built. */
  const keyboardShortcutsRef = useRef(keyboardShortcuts);
  // Thumbnail track actually applied to the LIVE player (undefined = none).
  // Compared against the desired URL so the track is (re)applied on player
  // readiness and on URL changes, but never redundantly.
  const appliedThumbnailVttRef = useRef<string | undefined>(undefined);
  // Caption operations are media-scoped. The generation rejects late emissions from
  // a sidecar load that was superseded by a source or caption change.
  const captionRef = useRef(caption);
  const captionTrackIdRef = useRef<string | null>(null);
  const captionLoadSubRef = useRef<OmakaseSubscription | null>(null);
  const captionControlSubRef = useRef<OmakaseSubscription | null>(null);
  const captionGenerationRef = useRef(0);
  // Set only after both registration and activation succeed. Unlike the exact
  // signed URL, this key is stable across signature refreshes.
  const loadedCaptionKeyRef = useRef<string | null>(null);
  const captionStateRef = useRef<OmakaseCaptionState>('unavailable');
  const [captionState, setCaptionState] = useState<OmakaseCaptionState>('unavailable');
  const publishCaptionState = useCallback((next: OmakaseCaptionState) => {
    if (captionStateRef.current === next) return;
    captionStateRef.current = next;
    setCaptionState(next);
  }, []);
  const captionIdentity = playbackIdentity(caption?.url);
  const captionKey = captionIdentity
    ? JSON.stringify([captionIdentity, caption?.language, caption?.label, caption?.default])
    : null;
  //: The URL the LIVE media was loaded from, and the position to restore into its
  //: replacement. Together these are what makes a signature refresh invisible.
  //:
  //: The player itself is no longer rebuilt when the URL changes — the media effect
  //: swaps the source in place — but a fresh `loadMainMedia` still starts at 0, so a
  //: viewer 20 minutes into a long asset was returned to the top by nothing more
  //: than a background refetch. `loadedUrlRef` is what lets the swap tell "the
  //: signature was refreshed" from "different media opened": only the former may
  //: carry a position across, and the latter MUST start at 0 or a position leaks
  //: into media it does not belong to.
  const loadedUrlRef = useRef<string | null>(null);
  const resumeAtRef = useRef<number | null>(null);
  //: For TAMS media the same URL can be loaded over a different range (a live window
  //: turning on-demand), and media time 0 is wherever each load begins, so a position
  //: carried across is FLOW time (Omakase's `mediaStartTime` + media time) and is put
  //: back by subtracting the new load's `mediaStartTime`. `loadedTamsStartRef` is the
  //: loaded media's `mediaStartTime` (null for anything but TAMS); `resumeIsFlowRef`
  //: says which kind of time `resumeAtRef` holds.
  const loadedTamsStartRef = useRef<number | null>(null);
  const resumeIsFlowRef = useRef(false);
  useEffect(() => {
    captionRef.current = caption;
  }, [caption]);

  useEffect(() => {
    eventsRef.current = events;
    initialVolumeRef.current = initialVolume;
    initialMutedRef.current = initialMuted;
    initialPlaybackRateRef.current = initialPlaybackRate;
    autoPlayRef.current = autoPlay;
    frameRateRef.current = frameRate;
    fileFormatRef.current = fileFormat;
    posterRef.current = poster;
    floatingTimeRef.current = floatingTime;
    tamsRef.current = tams;
  }, [
    events,
    initialVolume,
    initialMuted,
    initialPlaybackRate,
    autoPlay,
    frameRate,
    fileFormat,
    poster,
    floatingTime,
    tams,
  ]);

  const updateState = useCallback((updates: Partial<PlayerState>) => {
    setState((prev) => ({ ...prev, ...updates }));
  }, []);

  // Fire-and-forget subscribe for cold control Observables.
  const run = useCallback((obs: OmakaseObservable | undefined) => {
    try {
      obs?.subscribe({ error: () => {} });
    } catch {
      /* control not available yet */
    }
  }, []);

  /** Cancel caption work and subscribe to sidecar removal before media release. */
  const releaseCaptionTrack = useCallback(
    (player: OmakaseV1Player | null) => {
      captionGenerationRef.current += 1;
      captionLoadSubRef.current?.unsubscribe();
      captionLoadSubRef.current = null;
      captionControlSubRef.current?.unsubscribe();
      captionControlSubRef.current = null;
      captionTrackIdRef.current = null;
      loadedCaptionKeyRef.current = null;
      // Omakase can finish its internal registration after the outer load
      // subscription is closed, so a known track id is not sufficient cleanup.
      // This is a cold Observable: subscribing here is what performs the purge.
      if (player) run(player.player.removeAllSidecarTracks());
    },
    [run]
  );

  // Initialize player. Deps are ONLY url/playerId/theme — everything else is
  // applied to the live player (see module docs).
  useEffect(() => {
    let mounted = true;
    let retryTimeout: ReturnType<typeof setTimeout> | null = null;
    // Captured when init finds it. On unmount, passive-effect cleanup runs
    // AFTER React detaches the node (and nulls containerRef), so cleanup must
    // use this captured reference — releasing media on a detached element
    // still stops its decoder/network activity.
    let containerEl: HTMLElement | null = null;

    // No URL yet (e.g. the playback URL is still being resolved + signed) — stay
    // in the loading state. `hasUrl` (not `url`) is the dependency, so the FIRST
    // url flips this false->true and constructs the player, while a LATER url
    // change leaves it true and is handled in place by the media effect below
    // rather than rebuilding the player. See that effect for why.
    if (!hasUrl) {
      return;
    }

    const initPlayer = async (retryCount = 0) => {
      const maxRetries = 10;
      const retryDelay = 100;

      // Wait for the container element to exist in the DOM.
      containerEl = document.getElementById(playerId);
      if (!containerEl) {
        if (retryCount < maxRetries) {
          retryTimeout = setTimeout(() => {
            if (mounted) initPlayer(retryCount + 1);
          }, retryDelay);
          return;
        }
        logger.error(
          `[useOmakasePlayer] container "${playerId}" not found after ${maxRetries} retries`
        );
        setError('Player container not found');
        setIsLoading(false);
        return;
      }

      try {
        setIsLoading(true);
        setError(null);

        const omakase = await loadOmakaseModule();
        if (!mounted) return;
        omakaseModRef.current = omakase;

        const E = omakase.PlayerEventType;
        const AE = omakase.PlayerAudioEventType;
        const setTime = timeStore.getState().setCurrentTime;

        /**
         * Wire the event streams for a player (fresh or re-attached).
         * Subscriptions are tracked on the ref EAGERLY (not via a local array
         * assigned at the end): if a later subscribe throws mid-init, cleanup
         * can still unsubscribe everything created so far.
         */
        const wireEventSubscriptions = (player: OmakaseV1Player) => {
          const subs = subscriptionsRef.current;

          // Unified player event stream.
          const eventSub = player.player.onEvent$.subscribe({
            next: (event) => {
              if (!mounted || !event) return;
              const data = (event.data ?? {}) as Record<string, unknown>;
              switch (event.type) {
                case E.PLAYER_PLAY:
                  playingRef.current = true;
                  updateState({ playing: true, buffering: false });
                  eventsRef.current?.onPlay?.();
                  break;
                case E.PLAYER_PAUSE:
                  playingRef.current = false;
                  updateState({ playing: false });
                  eventsRef.current?.onPause?.();
                  break;
                case E.PLAYER_ENDED:
                  playingRef.current = false;
                  updateState({ playing: false });
                  eventsRef.current?.onEnded?.();
                  break;
                case E.PLAYER_PLAYBACK_PROGRESS: {
                  // High-frequency: goes to the time store, NOT React state.
                  const t = Number(data.currentTime ?? 0);
                  setTime(t);
                  eventsRef.current?.onTimeUpdate?.(t);
                  break;
                }
                case E.PLAYER_SEEKED: {
                  const t = Number(data.currentTime ?? 0);
                  setTime(t);
                  eventsRef.current?.onSeek?.(t);
                  break;
                }
                case E.PLAYER_BUFFERING:
                  updateState({ buffering: true });
                  eventsRef.current?.onBuffering?.(true);
                  break;
                case E.PLAYER_PLAYBACK_RATE_UPDATE:
                  if (data.playbackRate != null)
                    updateState({ playbackRate: Number(data.playbackRate) });
                  break;
                case E.PLAYER_MAIN_MEDIA_LOAD_ERROR: {
                  const msg = String(data.error ?? 'Video error');
                  updateState({ error: msg });
                  setError(msg);
                  eventsRef.current?.onError?.(msg);
                  break;
                }
                default:
                  break;
              }
            },
          });
          subs.push(eventSub);

          // Audio event stream → volume changes.
          const audioSub = player.player.audio.onEvent$.subscribe({
            next: (event) => {
              if (!mounted || !event) return;
              if (event.type === AE.PLAYER_AUDIO_CHANGE) {
                // Some players never set up an audio subsystem (e.g. the muted
                // stamp-theme card previews); the v1.x library throws "Audio not
                // set up" when its audio getters are touched. Read defensively so
                // that throw doesn't surface as an uncaught error.
                try {
                  const volume = player.player.audio.volume ?? 0;
                  updateState({ volume, muted: volume === 0 || player.player.audio.muted });
                  eventsRef.current?.onVolumeChange?.(volume);
                } catch {
                  /* audio not set up — nothing to report */
                }
              }
            },
          });
          subs.push(audioSub);
        };

        const chromingThemeMap: Record<OmakaseTheme, unknown> = {
          chromeless: omakase.ChromingTheme.CHROMELESS,
          omakase: omakase.ChromingTheme.OMAKASE,
          default: omakase.ChromingTheme.DEFAULT,
          stamp: omakase.ChromingTheme.STAMP,
          audio: omakase.ChromingTheme.AUDIO,
        };

        // Flat v1.x config. Themed (non-chromeless) chromings get a sensible
        // built-in control bar; chromeless renders no controls (custom UI).
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        const config: Record<string, any> = {
          playerHtmlElementId: playerId,
          chromingTheme: chromingThemeMap[theme],
        };

        // The 'default'/'omakase' chromings own a full control bar we tune here.
        // 'audio' gets the audio chroming config (waveform visualization +
        // audio control bar). 'stamp' keeps the library's minimal chroming
        // defaults except the fit/fill scale.
        if (theme === 'default' || theme === 'omakase') {
          config.chromingThemeConfig = buildDefaultThemeConfig(omakase, themeConfigRef.current);
        } else if (theme === 'audio') {
          config.chromingThemeConfig = buildAudioThemeConfig(omakase, themeConfigRef.current);
        } else if (theme === 'stamp') {
          config.chromingThemeConfig = buildStampThemeConfig(omakase, themeConfigRef.current);
        }

        if (watermarkRef.current) {
          config.chromingWatermark = watermarkRef.current;
        }

        // ONE authentication for the page: Omakase keeps it in a static that every
        // constructor overwrites, so every player passes the same object (see
        // `apiAuthentication`: the token on API requests, nothing anywhere else).
        config.authentication = apiAuthentication.authentication;

        // Serialize construction: on a grid page many cards init in the same
        // frame; constructors are heavy (Konva stages + chroming web
        // components), so they run one per task with main-thread yields in
        // between. The mounted check and playerRef assignment happen INSIDE
        // the queued task so an unmount while queued can never leak an
        // untracked instance.
        const player = await enqueueInit<OmakaseV1Player | null>(() => {
          if (!mounted) return null;
          // eslint-disable-next-line @typescript-eslint/no-explicit-any
          const p = new omakase.OmakasePlayer(config as any) as unknown as OmakaseV1Player;
          playerRef.current = p;
          return p;
        });
        if (!player || !mounted) return;

        wireEventSubscriptions(player);

        // The marker-bar port for THIS player instance. Built here rather than
        // lazily on demand so its identity is tied to the player's lifetime: a
        // consumer effect keyed on it runs once per player, and gets null the
        // moment the player is torn down.
        const onHostError = (message: string, error: unknown) =>
          logger.warn(`[useOmakasePlayer] ${message}`, {
            playerId,
            error: error instanceof Error ? error.message : String(error),
          });
        const chromingMarkerBarHost = createMarkerBarHost(player as unknown as MarkerBarPlayer, {
          MarkerTrack: omakase.MarkerTrack,
          TrackSource: omakase.TrackSource,
          destination: omakase.ChromingTrackDestination.MARKER_BARS,
          onError: onHostError,
        });
        setMarkerBarHost(chromingMarkerBarHost);

        // A standalone control bar attaches to the chroming's `media-controller`, which
        // the themed chromings (default, omakase, audio) have, and needs a library that
        // ships it (1.3+). Offered, not built: a surface that wants its controls outside
        // the player creates one through this host (see `controlBar/PlayerControlBar`).
        if (
          (theme === 'default' || theme === 'omakase' || theme === 'audio') &&
          omakase.ControlBar
        ) {
          controlBarHostRef.current?.disposeAll();
          const host = createControlBarHost(player, {
            ControlBar: omakase.ControlBar,
            baseMarkerBarHost: chromingMarkerBarHost,
            onError: onHostError,
          });
          controlBarHostRef.current = host;
          setControlBarHost(host);
        }

        // The theme's scrubber takes one bar of its own: the linked range (a search
        // match or an interview's span) goes there, inside Omakase's own timeline.
        if (omakase.ChromingTrackDestination.PROGRESS_BAR) {
          setProgressBarHost(
            createMarkerBarHost(player as unknown as MarkerBarPlayer, {
              MarkerTrack: omakase.MarkerTrack,
              TrackSource: omakase.TrackSource,
              destination: omakase.ChromingTrackDestination.PROGRESS_BAR,
              onError: onHostError,
            })
          );
        }

        // The selected-marker / current-lane treatment. Injected into the
        // chroming's shadow root because the app stylesheet cannot reach inside
        // it, and installed HERE because the chroming's elements are built during
        // construction — the helper watches for `media-theme` rather than assuming
        // it already exists. Idempotent, so a re-init cannot stack stylesheets.
        selectionStylesCleanupRef.current?.();
        selectionStylesCleanupRef.current = installMarkerSelectionStyles(playerId);

        // The theme's own bar, adjusted: skip buttons. Themed chromings only — they are
        // the ones with that bar.
        if (theme === 'default' || theme === 'omakase') {
          const skipSeconds = themeConfigRef.current?.skipSeconds;
          if (skipSeconds) retargetSkipButtons(player.chroming, skipSeconds);
        }
        // Keyboard shortcuts: also for `stamp`, the card chroming. The shortcut bar is a
        // hidden standalone `ControlBar` bound to the player, so it does not depend on the
        // visible theme, and a card player answers the same keys as the embedded one.
        if (theme === 'default' || theme === 'omakase' || theme === 'stamp') {
          shortcutsCleanupRef.current?.();
          const shortcutsMode = keyboardShortcutsRef.current;
          const install = () =>
            installOmakaseShortcuts(
              player,
              {
                playerId,
                playbackRates: themeConfigRef.current?.playbackRates ?? DEFAULT_PLAYBACK_RATES,
              },
              {
                ControlBar: omakase.ControlBar,
                onError: (message, error) =>
                  logger.warn(`[useOmakasePlayer] ${message}`, {
                    playerId,
                    error: error instanceof Error ? error.message : String(error),
                  }),
              }
            );
          const shortcutsScope = containerRef.current;
          shortcutsCleanupRef.current =
            shortcutsMode && omakase.ControlBar
              ? shortcutsMode === 'focus' && shortcutsScope
                ? createFocusScopedShortcuts(shortcutsScope, install)
                : install()
              : null;
        }

        // Construction is done. The MEDIA is loaded by a separate effect keyed on
        // `url`, so replacing a source reuses this player instead of destroying
        // it. Bumping the epoch is what releases that effect:
        // construction is async (module import + the serialized init queue), so
        // the media effect cannot simply read `playerRef` on its first run.
        if (!mounted) return;
        setPlayerEpoch((epoch) => epoch + 1);
      } catch (err) {
        if (mounted) {
          const msg = err instanceof Error ? err.message : 'Failed to initialize player';
          logger.error('[useOmakasePlayer] player initialization error', { error: msg });
          setError(msg);
          setIsLoading(false);
          eventsRef.current?.onError?.(msg);
        }
      }
    };

    initPlayer();

    // Publish the teardown for this player so the layout effect below can run
    // it while the container is still attached to the document. Idempotent:
    // whichever effect fires first clears the ref.
    const teardown = () => {
      mounted = false;
      if (retryTimeout) clearTimeout(retryTimeout);
      subscriptionsRef.current.forEach((sub) => {
        try {
          sub.unsubscribe();
        } catch {
          /* subscription already closed */
        }
      });
      subscriptionsRef.current = [];
      // Sidecars belong to the outgoing media and must be removed while its player
      // API is still live. The cold removal Observable is subscribed before destroy.
      releaseCaptionTrack(playerRef.current);
      // Drop marker bars before the player goes: they hold subscriptions to its
      // chroming, and destroying underneath them strands those subscriptions.
      releaseMediaScopedResources();
      // The shortcut bar is wired to this player's chroming: it goes first.
      shortcutsCleanupRef.current?.();
      shortcutsCleanupRef.current = null;
      // Standalone control bars are wired to this player's chroming: they go first too.
      controlBarHostRef.current?.disposeAll();
      controlBarHostRef.current = null;
      setControlBarHost(null);
      setMarkerBarHost(null);
      setProgressBarHost(null);
      // Before `hardDestroyPlayer`, which empties the container and takes the
      // chroming's shadow root (and our stylesheet) with it.
      selectionStylesCleanupRef.current?.();
      selectionStylesCleanupRef.current = null;
      hardDestroyPlayer(playerRef.current, containerEl ?? containerRef.current);
      playerRef.current = null;
      playingRef.current = false;
      appliedThumbnailVttRef.current = undefined;
      // No live media left, so there is no "same media" for the next load to resume
      // into. Left set, a rebuilt player would compare the incoming URL against media
      // that no longer exists.
      loadedUrlRef.current = null;
      resumeAtRef.current = null;
      loadedTamsStartRef.current = null;
      resumeIsFlowRef.current = false;
      timeStore.getState().reset();
      setIsReady(false);
    };
    teardownRef.current = teardown;

    return () => {
      // Normally the layout effect already tore down (and nulled the ref).
      // This is the fallback for the case where this passive effect re-runs
      // without the layout effect firing.
      mounted = false;
      if (teardownRef.current) {
        teardownRef.current = null;
        teardown();
      }
    };
  }, [
    hasUrl,
    playerId,
    theme,
    timeStore,
    updateState,
    run,
    releaseMediaScopedResources,
    releaseCaptionTrack,
  ]);

  /**
   * A LAYOUT effect, not a passive one. React runs passive cleanup for a deleted subtree
   * after detaching its DOM, by which point the library cannot resolve its container and
   * `destroy()` throws on its first step — and since that destroy is one comma-chained
   * expression, every later step is skipped and leaks. Layout cleanup runs while the
   * container is still attached.
   *
   * `url` is deliberately not a dependency: a source change must not destroy the player.
   * `playerId` is, which keeps the retry rebuild working.
   */
  useLayoutEffect(() => {
    return () => {
      const teardown = teardownRef.current;
      if (teardown) {
        teardownRef.current = null;
        teardown();
      }
    };
  }, [hasUrl, playerId, theme]);

  /**
   * Source transitions swap media in place rather than rebuilding the player.
   *
   * `mediaGenerationRef` is why that is safe: two loads can be in flight against one
   * live player, and the init effect's `mounted` flag cannot tell a superseded callback
   * from the current one. Every async continuation below re-checks the generation.
   *
   * `isReady` still cycles false -> true on every source change; `OmakaseVideoPlayer`
   * re-applies a deep-link seek on that transition and `VideoViewer` re-reads the
   * video's intrinsic dimensions.
   */
  useEffect(() => {
    const player = playerRef.current;
    if (!player || !url) return;

    const generation = ++mediaGenerationRef.current;
    let cancelled = false;
    let loadSub: OmakaseSubscription | null = null;
    let unloadSub: OmakaseSubscription | null = null;

    /** A callback from a superseded source must do nothing at all. */
    const isStale = () => cancelled || generation !== mediaGenerationRef.current;

    // Per-SOURCE reset. Everything here is media-scoped; the player instance,
    // its two event subscriptions, its chroming and its controls all survive.
    //
    // Caption sidecars and marker bars go FIRST, before the unload below and before
    // any load. Both are attached to the outgoing media; leaving either registered
    // would retain subscriptions after its decoder is gone.
    releaseCaptionTrack(player);
    releaseMediaScopedResources();
    publishCaptionState(captionRef.current?.url ? 'loading' : 'unavailable');
    setIsReady(false);
    setError(null);
    setIsLoading(true);
    // Captured before the reset below, and only for the SAME media (see
    // `playbackIdentity`) — a presigned refresh differs only in the query, and that is
    // the case where restarting at 0 is pure loss.
    //
    // A pending position is kept rather than recomputed: two refreshes can land before
    // the first load settles, and by the second run the clock has been reset, so reading
    // it again yields 0. Cleared only when the media changes.
    //
    // `> 0` because restoring 0 would add a redundant seek on a first load.
    if (!isSameMedia(loadedUrlRef.current, url)) {
      resumeAtRef.current = null;
    } else if (resumeAtRef.current === null) {
      const previousTime = timeStore.getState().currentTime;
      const tamsStart = loadedTamsStartRef.current;
      resumeIsFlowRef.current = tamsStart !== null;
      resumeAtRef.current =
        previousTime > 0 ? (tamsStart !== null ? tamsStart + previousTime : previousTime) : null;
    }
    timeStore.getState().reset();
    // The hover-thumbnail VTT is per-asset, and its live-apply effect is guarded
    // by this ref — without clearing it, a new source whose VTT URL happens to
    // match the previous one would never have the track re-applied.
    appliedThumbnailVttRef.current = undefined;

    const loadNextSource = () => {
      if (isStale()) return;

      // A frameRate hint lets the player render frame-accurate timecode and
      // frame stepping. It is a LOAD option, so this is the only point at which
      // a changed frameRate can take effect.
      //
      // `fileFormatType` rides along for the same reason, and matters more: without it
      // the library probes for the format (URL extension → HEAD request → metadata read)
      // and a source that resolves to no format at all cannot select an engine and
      // renders black. See `fileFormat.ts`.
      //
      // `forceSkipMetadataResolution` is DERIVED, never a caller option — see
      // `canSkipMetadataResolution` for the rule and the leak it closes.
      //
      // A TAMS load carries only its own options: Omakase validates them as a schema of
      // their own, and the file hints above mean nothing to a manifest it builds itself.
      const fr = frameRateRef.current;
      const format = fileFormatRef.current;
      const posterUrl = posterRef.current;
      const skipMetadata = canSkipMetadataResolution(format, fr);
      const tamsLoad = tamsRef.current;
      const loadOptions = tamsLoad
        ? {
            mainMediaType: 'TAMS',
            ...(tamsLoad.timerange ? { timerange: tamsLoad.timerange } : {}),
            ...(!tamsLoad.timerange && tamsLoad.duration ? { duration: tamsLoad.duration } : {}),
          }
        : fr != null || format != null || posterUrl || skipMetadata
          ? {
              ...(fr != null ? { frameRate: fr } : {}),
              ...(format != null ? { fileFormatType: format } : {}),
              ...(posterUrl ? { poster: posterUrl } : {}),
              ...(skipMetadata ? { forceSkipMetadataResolution: true } : {}),
            }
          : undefined;

      loadSub = player.loadMainMedia(url, loadOptions).subscribe({
        next: (mainMedia) => {
          if (isStale()) return;
          // Re-applied per load in case the theme rebuilt its bar; a no-op otherwise.
          const skipSeconds = themeConfigRef.current?.skipSeconds;
          if (skipSeconds) retargetSkipButtons(player.chroming, skipSeconds);
          logger.debug('[useOmakasePlayer] main media loaded', { duration: mainMedia?.duration });
          const duration = Number(mainMedia?.duration ?? 0);
          const reportedStart = mainMedia?.tamsMetadata?.mediaStartTime;
          const tamsStart = typeof reportedStart === 'number' ? reportedStart : null;
          setTamsMediaStartTime(tamsStart);
          loadedTamsStartRef.current = tamsStart;
          timeStore.getState().setDuration(duration);
          updateState({ duration });
          loadedUrlRef.current = url;

          // Put the viewer back where they were, before anything else observes
          // readiness. A signature refresh is not an event the viewer caused, so it
          // must not move them.
          //
          // NOT applied when the source genuinely changed — `resumeAtRef` is only set
          // for a same-media swap. Deliberately does NOT contend with a `?t=` deep
          // link either: `AssetDetailPage` re-applies its offset on the ready
          // transition, which runs after this in a React effect, so an explicit
          // moment link still wins. That is the existing behaviour and this does not
          // change it; the viewer being rescued here is the one with no `?t=` at all.
          //
          // A FLOW-time position (TAMS, see `loadedTamsStartRef`) is placed on the new
          // load's own clock, and dropped when the new load does not reach back to it.
          const pending = resumeAtRef.current;
          const pendingIsFlow = resumeIsFlowRef.current;
          resumeAtRef.current = null;
          resumeIsFlowRef.current = false;
          const resumeAt =
            pending === null
              ? null
              : pendingIsFlow
                ? tamsStart !== null && pending >= tamsStart
                  ? pending - tamsStart
                  : null
                : pending;
          if (resumeAt !== null && resumeAt > 0) {
            // Clamped to the new media's duration: a source whose length shrank
            // would otherwise take a seek past its end.
            const target = duration > 0 ? Math.min(resumeAt, duration) : resumeAt;
            logger.debug('[useOmakasePlayer] restoring position across a source refresh', {
              resumeAt: target,
            });
            run(player.player.seekTo(target));
            timeStore.getState().setCurrentTime(target);
          }

          // Before readiness, so a consumer keyed on it sees the new load and readiness in
          // the same render.
          setMediaLoadId(generation);
          setIsReady(true);
          setIsLoading(false);
          eventsRef.current?.onReady?.();

          // Themed chromings show the built-in floating time readout
          // (interactive — click opens timecode-edit seeking) instead of a
          // hand-rolled overlay.
          if ((theme === 'default' || theme === 'omakase') && floatingTimeRef.current) {
            run(player.chroming.setFloatingTimeVisible(true, true));
          }

          // Guard: if the audio subsystem failed to initialize (e.g. its
          // silent-WAV bootstrap was blocked), touching audio throws
          // "Audio not set up" in v1.x — degrade to a silent preview.
          try {
            run(player.player.audio.setVolume(Math.max(0, Math.min(1, initialVolumeRef.current))));
            if (initialMutedRef.current) {
              run(player.player.audio.setMuted(true));
            }
          } catch {
            /* audio not set up */
          }
          run(player.player.setPlaybackRate(initialPlaybackRateRef.current));
          if (autoPlayRef.current) run(player.player.play());
        },
        error: (err: unknown) => {
          if (isStale()) return;
          const msg = err instanceof Error ? err.message : 'Failed to load video';
          logger.error('[useOmakasePlayer] error loading main media', { error: msg });
          setError(msg);
          setIsLoading(false);
          eventsRef.current?.onError?.(msg);
        },
      });
    };

    // A same-origin `/media/*` source is authorized by the media-session cookies, and
    // Omakase's first act is a fetch (the format HEAD probe) that cannot be healed by the
    // DOM error listener the way an <img> or <video> can. On a cold deep link that probe
    // raced the `POST /media/access-session` mint, got 403, and the player failed with
    // "Cannot resolve fileFormat" — and a retry raced it the same way. Waiting is bounded
    // (whenMediaSessionReady resolves on timeout), and a presigned or cross-origin URL
    // needs no cookie, so it loads immediately.
    const loadWhenAuthorized = () => {
      // A TAMS load's first requests go to the API: have the viewer's token in hand.
      if (tamsRef.current) {
        void primeApiToken().then(loadNextSource);
        return;
      }
      if (!isSignedMediaSrc(url)) {
        loadNextSource();
        return;
      }
      void whenMediaSessionReady().then(loadNextSource);
    };

    // First load on a fresh player: nothing to release.
    if (!player.player.isMainMediaLoaded) {
      loadWhenAuthorized();
      return () => {
        cancelled = true;
        loadSub?.unsubscribe();
      };
    }

    // Replacing a source. Pause first so the outgoing decoder stops immediately
    // rather than during whatever the unload does internally.
    try {
      run(player.player.pause());
    } catch {
      /* nothing playing */
    }

    unloadSub = player.player.unloadMainMedia().subscribe({
      next: () => {
        if (isStale()) return;
        // A silent failure here means the old media is still buffering underneath the
        // new one, which is the leak this path exists to prevent.
        if (player.player.isMainMediaLoaded) {
          logger.warn(
            '[useOmakasePlayer] main media still loaded after unloadMainMedia — loading anyway',
            { playerId }
          );
        }
        loadWhenAuthorized();
      },
      error: (err: unknown) => {
        if (isStale()) return;
        // Do NOT strand the surface on a failed unload: the user asked for a
        // different source. Load over the top and record it — if this fires in
        // the field it is the signal to escalate to the native fallback.
        logger.warn('[useOmakasePlayer] unloadMainMedia failed — loading over the top', {
          playerId,
          error: err instanceof Error ? err.message : String(err),
        });
        loadWhenAuthorized();
      },
    });

    return () => {
      cancelled = true;
      loadSub?.unsubscribe();
      unloadSub?.unsubscribe();
    };
    // `playerEpoch` is the handshake with construction: it changes when a new
    // player instance exists, which is when this effect must load into it.
  }, [
    url,
    tamsKey,
    playerEpoch,
    playerId,
    theme,
    timeStore,
    updateState,
    run,
    releaseMediaScopedResources,
    releaseCaptionTrack,
    publishCaptionState,
  ]);

  // A poster that arrives after the load began (its lookup runs in parallel with the media
  // resolving). Set on the element only while nothing has played: the native poster is
  // already hidden once playback or a seek has happened, but writing it then would flash a
  // stale picture over a frame the viewer chose.
  useEffect(() => {
    const video = containerRef.current?.querySelector('video');
    // No poster for this source: drop the previous one, or a still of the asset's own
    // media stays over a different file (a portrait reframed copy) until it plays.
    if (!poster) {
      video?.removeAttribute('poster');
      return;
    }
    if (!video || video.getAttribute('poster') === poster) return;
    if (video.currentTime > 0 || !video.paused) return;
    video.setAttribute('poster', poster);
  }, [poster, playerEpoch, isReady]);

  // Keep the time store on the element's position while paused. Omakase reports time only
  // while playing and on its own seeks, so a position the media layer sets itself (a live
  // load starting at its live edge, ~an hour in) left the store at 0 until play: the page's
  // playhead and a live source's "Recorded" time then read the start of the load.
  useEffect(() => {
    if (!isReady) return;
    const video = containerRef.current?.querySelector('video');
    if (!video) return;
    const sync = () => {
      if (video.paused && Number.isFinite(video.currentTime)) {
        timeStore.getState().setCurrentTime(video.currentTime);
      }
    };
    sync();
    video.addEventListener('seeked', sync);
    video.addEventListener('timeupdate', sync);
    return () => {
      video.removeEventListener('seeked', sync);
      video.removeEventListener('timeupdate', sync);
    };
  }, [isReady, mediaLoadId, playerEpoch, timeStore]);

  // Apply themeConfig changes to the LIVE player (no re-init).
  useEffect(() => {
    const prev = themeConfigRef.current;
    themeConfigRef.current = themeConfig;
    const player = playerRef.current;
    const omakase = omakaseModRef.current;
    if (!player || !omakase || !isReady) return;
    if (theme === 'chromeless') return;
    if (JSON.stringify(prev) === JSON.stringify(themeConfig)) return;
    const built =
      theme === 'audio'
        ? buildAudioThemeConfig(omakase, themeConfig)
        : theme === 'stamp'
          ? buildStampThemeConfig(omakase, themeConfig)
          : buildDefaultThemeConfig(omakase, themeConfig);
    run(player.chroming.setThemeConfig(built));
  }, [themeConfig, theme, isReady, run]);

  // Apply watermark changes to the LIVE player (no re-init).
  useEffect(() => {
    const prev = watermarkRef.current;
    watermarkRef.current = watermark;
    const player = playerRef.current;
    if (!player || !isReady || prev === watermark) return;
    run(player.chroming.setWatermark(watermark));
  }, [watermark, isReady, run]);

  // Apply the thumbnail scrub track to the LIVE player (no re-init).
  // Runs on readiness AND on URL changes: the VTT URL usually resolves after
  // the player initializes, so this cannot be an init-time config value.
  useEffect(() => {
    const player = playerRef.current;
    if (!player || !isReady) return;
    // Chromeless renders no built-in progress bar — nothing to attach to.
    if (theme === 'chromeless') return;
    const desired = thumbnailVttUrl || undefined;
    if (appliedThumbnailVttRef.current === desired) return;
    appliedThumbnailVttRef.current = desired;
    // A thumbnail track is always WebVTT, so say so: without the hint Omakase probes the
    // URL's extension and then sends a HEAD, and the live player's shifted `blob:` track
    // has no extension and refuses HEAD (ERR_METHOD_NOT_SUPPORTED), so it never loaded.
    // Options replace Omakase's defaults rather than merging with them, and its loadTrack
    // refuses options whose `trackType` is not THUMBNAIL_TRACK, so both are passed.
    run(
      player.chroming.setThumbnailTrack(
        desired,
        desired === undefined ? undefined : { trackType: 'THUMBNAIL_TRACK', fileFormatType: 'VTT' }
      )
    );
  }, [thumbnailVttUrl, isReady, theme, run]);

  // Caption WebVTT is a player sidecar, distinct from the chroming's thumbnail VTT.
  // Observe the exact signed URL so a new signature retries a failed load. Once a
  // track has loaded for the same logical descriptor, query-only refreshes leave it
  // in place. Main-media generation still invalidates every async continuation.
  useEffect(() => {
    const player = playerRef.current;
    const desired = captionRef.current;
    if (!player || !isReady || !desired || !captionIdentity || !captionKey) {
      releaseCaptionTrack(player);
      publishCaptionState('unavailable');
      return;
    }

    // The exact URL changed, but this logical caption is already active. Preserve
    // the installed track rather than registering a duplicate for a fresh signature.
    if (captionTrackIdRef.current && loadedCaptionKeyRef.current === captionKey) {
      return;
    }

    // Purge both known and internally pending sidecars before every attempt. The
    // previous outer subscription may have been closed without stopping Omakase's
    // internal registration.
    releaseCaptionTrack(player);
    const mediaGeneration = mediaGenerationRef.current;
    const generation = ++captionGenerationRef.current;
    let cancelled = false;
    let loadSub: OmakaseSubscription | null = null;
    let controlSub: OmakaseSubscription | null = null;
    const isStale = () =>
      cancelled ||
      generation !== captionGenerationRef.current ||
      mediaGeneration !== mediaGenerationRef.current;
    const removeStaleTrack = (trackId: string) => {
      run(player.player.removeSidecarTrack(trackId));
    };

    publishCaptionState('loading');
    const omakase = omakaseModRef.current;
    if (!omakase) {
      releaseCaptionTrack(player);
      publishCaptionState('unavailable');
      return;
    }

    loadSub = player.player
      .loadSidecarTrack(desired.url, {
        trackType: omakase.TrackType.TEXT_TRACK,
        args: {
          label: desired.label,
          kind: 'captions',
          srclang: desired.language,
          default: true,
        },
      })
      .subscribe({
        next: (track) => {
          if (isStale()) {
            removeStaleTrack(track.id);
            return;
          }
          captionTrackIdRef.current = track.id;
          controlSub = player.player.text.switchTrack(track.id, true).subscribe({
            next: () => {
              if (isStale()) {
                removeStaleTrack(track.id);
                return;
              }
              loadedCaptionKeyRef.current = captionKey;
              publishCaptionState('visible');
            },
            error: (err) => {
              if (isStale()) return;
              releaseCaptionTrack(player);
              publishCaptionState('unavailable');
              logger.warn('[useOmakasePlayer] failed to activate caption track', {
                error: err instanceof Error ? err.message : String(err),
              });
            },
          });
          if (isStale()) controlSub.unsubscribe();
          else captionControlSubRef.current = controlSub;
        },
        error: (err) => {
          if (isStale()) return;
          releaseCaptionTrack(player);
          publishCaptionState('unavailable');
          logger.warn('[useOmakasePlayer] failed to load caption track', {
            error: err instanceof Error ? err.message : String(err),
          });
        },
      });
    if (isStale()) loadSub.unsubscribe();
    else captionLoadSubRef.current = loadSub;

    return () => {
      cancelled = true;
      if (captionGenerationRef.current === generation) captionGenerationRef.current += 1;
      loadSub?.unsubscribe();
      controlSub?.unsubscribe();
      if (captionLoadSubRef.current === loadSub) captionLoadSubRef.current = null;
      if (captionControlSubRef.current === controlSub) captionControlSubRef.current = null;
    };
  }, [
    caption?.url,
    captionIdentity,
    captionKey,
    isReady,
    playerEpoch,
    run,
    releaseCaptionTrack,
    publishCaptionState,
  ]);

  const setCaptionVisible = useCallback(
    (visible: boolean) => {
      const player = playerRef.current;
      const trackId = captionTrackIdRef.current;
      if (!player || !trackId) return;
      const generation = captionGenerationRef.current;
      captionControlSubRef.current?.unsubscribe();
      const operation = visible ? player.player.text.show() : player.player.text.hide();
      const sub = operation.subscribe({
        next: () => {
          if (generation !== captionGenerationRef.current) return;
          publishCaptionState(visible ? 'visible' : 'hidden');
        },
        error: (err) => {
          if (generation !== captionGenerationRef.current) return;
          logger.warn('[useOmakasePlayer] failed to change caption visibility', {
            error: err instanceof Error ? err.message : String(err),
          });
        },
      });
      captionControlSubRef.current = sub;
    },
    [publishCaptionState]
  );
  const controls: PlayerControls = {
    play: useCallback(() => {
      run(playerRef.current?.player.play());
    }, [run]),

    pause: useCallback(() => {
      run(playerRef.current?.player.pause());
    }, [run]),

    togglePlay: useCallback(() => {
      const p = playerRef.current;
      if (!p) return;
      run(playingRef.current ? p.player.pause() : p.player.play());
    }, [run]),

    seek: useCallback(
      (time: number) => {
        const p = playerRef.current;
        if (p) {
          run(p.player.seekTo(time));
          timeStore.getState().setCurrentTime(time);
        }
      },
      [run, timeStore]
    ),

    seekBy: useCallback(
      (deltaSeconds: number) => {
        run(playerRef.current?.player.seekFromCurrentTime(deltaSeconds));
      },
      [run]
    ),

    stepFrames: useCallback(
      (frames: number) => {
        const p = playerRef.current;
        const omakase = omakaseModRef.current;
        if (!p || !omakase) return;
        // Frame stepping is only meaningful while paused.
        if (playingRef.current) run(p.player.pause());
        run(p.player.seekFromCurrentTime(frames, omakase.MediaTemporalFormat.FRAME_COUNT));
      },
      [run]
    ),

    setVolume: useCallback(
      (volume: number) => {
        const p = playerRef.current;
        if (p) {
          const clamped = Math.max(0, Math.min(1, volume));
          try {
            run(p.player.audio.setVolume(clamped));
          } catch {
            /* audio not set up */
          }
          updateState({ volume: clamped, muted: clamped === 0 });
        }
      },
      [run, updateState]
    ),

    setPlaybackRate: useCallback(
      (rate: number) => {
        const p = playerRef.current;
        if (p) {
          run(p.player.setPlaybackRate(rate));
          updateState({ playbackRate: rate });
        }
      },
      [run, updateState]
    ),

    toggleFullscreen: useCallback(() => {
      const p = playerRef.current;
      if (p) {
        run(p.player.toggleFullScreen());
        updateState({ fullscreen: p.player.isFullScreen?.() ?? !state.fullscreen });
      }
    }, [run, updateState, state.fullscreen]),

    toggleMute: useCallback(() => {
      const p = playerRef.current;
      if (p) {
        try {
          run(p.player.audio.toggleMuted());
        } catch {
          /* audio not set up */
        }
        updateState({ muted: !state.muted });
      }
    }, [run, updateState, state.muted]),

    destroy: useCallback(() => {
      subscriptionsRef.current.forEach((sub) => {
        try {
          sub.unsubscribe();
        } catch {
          /* subscription already closed */
        }
      });
      subscriptionsRef.current = [];
      // Same ordering on unmount as on a theme/player rebuild.
      releaseCaptionTrack(playerRef.current);
      releaseMediaScopedResources();
      // The shortcut bar is wired to this player's chroming: it goes first.
      shortcutsCleanupRef.current?.();
      shortcutsCleanupRef.current = null;
      // Standalone control bars are wired to this player's chroming: they go first too.
      controlBarHostRef.current?.disposeAll();
      controlBarHostRef.current = null;
      setControlBarHost(null);
      setMarkerBarHost(null);
      setProgressBarHost(null);
      selectionStylesCleanupRef.current?.();
      selectionStylesCleanupRef.current = null;
      hardDestroyPlayer(playerRef.current, containerRef.current);
      playerRef.current = null;
      playingRef.current = false;
      appliedThumbnailVttRef.current = undefined;
      // No live media left, so there is no "same media" for the next load to resume
      // into. Left set, a rebuilt player would compare the incoming URL against media
      // that no longer exists.
      loadedUrlRef.current = null;
      resumeAtRef.current = null;
      loadedTamsStartRef.current = null;
      resumeIsFlowRef.current = false;
      timeStore.getState().reset();
      setIsReady(false);
    }, [timeStore, releaseMediaScopedResources, releaseCaptionTrack]),
  };

  return {
    containerRef,
    state,
    controls,
    timeStore,
    isReady,
    isLoading,
    error,
    captionState,
    setCaptionVisible,
    markerBarHost,
    progressBarHost,
    tamsMediaStartTime,
    mediaLoadId,
    controlBarHost,
  };
}
