/**
 * Shared Player Library
 *
 * The central player system for Media Lake: a single Omakase Player engine
 * (`useOmakasePlayer`), a per-instance high-frequency time store
 * (`playerTimeStore`), JKL shuttle transport (`usePlayerShuttle`), and the
 * shared player types. Used by the asset-detail players, the asset/search
 * card stamp previews, and any future player embeds.
 */

export { useOmakasePlayer, preloadOmakasePlayer, DEFAULT_PLAYBACK_RATES } from './useOmakasePlayer';
export { toOmakaseFileFormat } from './fileFormat';
export { createControlBarHost } from './controlBarHost';
export type {
  ControlBarHost,
  ControlBarHandle,
  ControlBarOptions,
  ControlBarHostDeps,
} from './controlBarHost';
export type { OmakaseFileFormat } from './fileFormat';
export type {
  UseOmakasePlayerOptions,
  UseOmakasePlayerReturn,
  OmakaseCaptionTrack,
  OmakaseCaptionState,
  TamsLoad,
} from './useOmakasePlayer';

export { createPlayerTimeStore, usePlayerCurrentTime, usePlayerDuration } from './playerTimeStore';
export type { PlayerTimeState, PlayerTimeStore } from './playerTimeStore';

export { usePlayerShuttle, SHUTTLE_STOPS } from './usePlayerShuttle';
export type {
  UsePlayerShuttleOptions,
  UsePlayerShuttleReturn,
  ShuttleRate,
} from './usePlayerShuttle';

export { createTimelineHost, msToTemporalSeconds, temporalSpanToMs } from './timelineHost';
export type {
  TimelineHost,
  TimelineHandle,
  TrimMarkerLaneHandle,
  TimelinePlayer,
  TimelineHostDeps,
  SpanMs,
} from './timelineHost';

export type {
  PlayerState,
  PlayerEvents,
  PlayerControls,
  OmakaseTheme,
  OmakaseThemeConfig,
  ControlBarVisibility,
} from './types';
export {
  installOmakaseShortcuts,
  retargetSkipButtons,
  shortcutsTemplateHtml,
} from './inPlayerControls';
