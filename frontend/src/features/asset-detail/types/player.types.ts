/**
 * Player Types — asset-detail feature.
 *
 * The player engine's core types (state, events, controls, themes) live in
 * the shared player library (`@/shared/player`) and are re-exported here for
 * feature-internal convenience. Only the types that reference feature domain
 * models (e.g. `Asset`) are defined locally.
 */

import type { SearchMatchSpan } from '@/shared/player/searchMatchBar';
import type { Asset } from './asset.types';
import type { PlayerEvents, PlayerControls } from '@/shared/player';

// Core player types — single source of truth in the shared player library.
export type {
  PlayerState,
  PlayerEvents,
  PlayerControls,
  OmakaseTheme,
  OmakaseThemeConfig,
  ControlBarVisibility,
} from '@/shared/player';

/**
 * Common props for all player components
 */
export interface PlayerProps {
  /** Asset to display */
  asset: Asset;
  /** Event callbacks */
  events?: PlayerEvents;
  /** Whether to autoplay on load */
  autoPlay?: boolean;
  /** Initial volume (0-1) */
  initialVolume?: number;
  /** Additional CSS class names */
  className?: string;
  /** Callback when player controls are ready */
  onControlsReady?: (controls: PlayerControls) => void;
  /**
   * The span a search result said matched, in seconds.
   *
   * On `PlayerProps` rather than only on the video player because EVERY timed player
   * should be able to mark it — an audio asset's transcript match is the same idea, and a
   * prop only the video player accepted would make that a second mechanism later.
   * Players that cannot mark a span ignore it.
   */
  matchSpan?: SearchMatchSpan | null;
  /**
   * Where the page opens, in seconds (the route's `?t=`), independent of any highlighted
   * span: a bare `?t=` has no end and so no {@link matchSpan}, but it still names a moment.
   * Used to show the frame at that moment before the video plays. Players with no stills
   * ignore it.
   */
  startSeconds?: number;
  /**
   * Mounted outside the asset page (an entity page's card or hero): the player keeps its
   * time to itself instead of driving the page's time store, resumes no stored position,
   * reads no lanes, and binds its keyboard shortcuts only while it is in use.
   */
  embedded?: boolean;
}

/**
 * Video quality level
 */
export interface QualityLevel {
  /** Quality label (e.g., "1080p", "720p") */
  label: string;
  /** Source URL for this quality */
  src: string;
  /** Bitrate in bps */
  bitrate?: number;
  /** Width in pixels */
  width?: number;
  /** Height in pixels */
  height?: number;
}

/**
 * Caption/subtitle track
 */
export interface CaptionTrack {
  /** Track label (e.g., "English", "Spanish") */
  label: string;
  /** Language code (e.g., "en", "es") */
  language: string;
  /** Source URL for the caption file */
  src: string;
  /** Whether this is the default track */
  default?: boolean;
}
