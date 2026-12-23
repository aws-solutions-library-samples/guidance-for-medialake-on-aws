/**
 * Shared player types — the engine's state, events and control surfaces.
 *
 * `currentTime` is deliberately NOT in {@link PlayerState}: it changes several times a
 * second during playback, and in React state it would re-render every consumer on each
 * tick. It lives in the per-player {@link import('./playerTimeStore').PlayerTimeStore},
 * which components subscribe to selectively and imperative callers read without
 * subscribing.
 */

/**
 * Player playback state (low-frequency fields only — see module note).
 */
export interface PlayerState {
  /** Whether media is currently playing */
  playing: boolean;
  /** Total duration in seconds (set once when media loads) */
  duration: number;
  /** Volume level (0-1) */
  volume: number;
  /** Whether audio is muted */
  muted: boolean;
  /** Playback speed multiplier */
  playbackRate: number;
  /** Whether player is in fullscreen mode */
  fullscreen: boolean;
  /** Current error message (if any) */
  error: string | null;
  /** Whether media is buffering */
  buffering: boolean;
  /** Buffered percentage (0-100) */
  buffered: number;
}

/**
 * Player event callbacks
 */
export interface PlayerEvents {
  /** Called when playback starts */
  onPlay?: () => void;
  /** Called when playback pauses */
  onPause?: () => void;
  /** Called when user seeks to a position */
  onSeek?: (time: number) => void;
  /** Called on playback time update */
  onTimeUpdate?: (time: number) => void;
  /** Called when volume changes */
  onVolumeChange?: (volume: number) => void;
  /** Called when an error occurs */
  onError?: (error: string) => void;
  /** Called when playback ends */
  onEnded?: () => void;
  /** Called when media is ready to play */
  onReady?: () => void;
  /** Called when buffering state changes */
  onBuffering?: (buffering: boolean) => void;
  /** Called when fullscreen state changes */
  onFullscreenChange?: (fullscreen: boolean) => void;
}

/**
 * Player control methods
 */
export interface PlayerControls {
  /** Start playback */
  play: () => void;
  /** Pause playback */
  pause: () => void;
  /** Toggle play/pause based on the player's actual playing state */
  togglePlay: () => void;
  /** Seek to a specific time in seconds */
  seek: (time: number) => void;
  /** Seek relative to the current position by a delta in seconds */
  seekBy: (deltaSeconds: number) => void;
  /**
   * Step relative to the current position by a number of frames (negative =
   * backward). Frame-accurate when the media was loaded with a frame rate.
   */
  stepFrames: (frames: number) => void;
  /** Set volume level (0-1) */
  setVolume: (volume: number) => void;
  /** Set playback speed multiplier */
  setPlaybackRate: (rate: number) => void;
  /** Toggle fullscreen mode */
  toggleFullscreen: () => void;
  /** Toggle mute state */
  toggleMute: () => void;
  /** Destroy player and cleanup resources */
  destroy: () => void;
}

/**
 * Player themes, mapped to v1.x `ChromingTheme` internally.
 *
 * - `chromeless`: no chroming; render custom controls over the video.
 * - `default` / `omakase`: full built-in control bar.
 * - `stamp`: thumbnail-sized chroming that fills its container and supplies its own
 *   floating play/mute controls. CSS sizing variables are ignored in this theme.
 * - `audio`: waveform visualization plus an audio control bar. Size via
 *   `audioPlayerSize` — both current callers pass `full`.
 */
export type OmakaseTheme = 'chromeless' | 'omakase' | 'default' | 'stamp' | 'audio';

/** Control bar visibility options. */
export type ControlBarVisibility = 'enabled' | 'disabled' | 'fullscreen-only';

/** Controls available in the audio-theme control bar (maps to `AudioThemeControl`). */
export type AudioThemeControlName = 'play' | 'scrubber' | 'time' | 'volume' | 'playbackRate';

/**
 * Floating (overlay) controls the audio chroming can render on top of the
 * waveform (maps to `AudioThemeFloatingControl`).
 */
export type AudioThemeFloatingControlName = 'playbackControls' | 'helpMenu';

/**
 * Theme configuration. The built-in (default/omakase/audio) chromings own
 * their control bar; we expose the knobs that map cleanly onto the library's
 * `DefaultThemeConfig` / `AudioThemeConfig`.
 */
export interface OmakaseThemeConfig {
  /** Control bar visibility. */
  controlBarVisibility?: ControlBarVisibility;
  /** Available playback rates for the playback-rate control. */
  playbackRates?: number[];
  /**
   * Default/omakase themes — show the theme's transport row (frame back / forward beside
   * play) and turn its ten-frame buttons into skips of this many seconds. Unset keeps the
   * plain bar.
   */
  skipSeconds?: number;
  /**
   * Default/omakase themes: what the time readout counts. `timecode` (frames, from the
   * media's own start time) suits a file; `elapsed` (hours, minutes, seconds into the
   * asset) suits a live source, whose start time is the store's raw stamp and whose
   * frame count drifts from the clock at 29.97 fps.
   * @default 'timecode'
   */
  timeDisplay?: 'timecode' | 'elapsed';
  /**
   * Audio theme only — player size. `full` for the detail view, `compact`
   * for thumbnail-sized embeds (asset cards).
   * @default 'full'
   */
  audioPlayerSize?: 'full' | 'compact';
  /**
   * Audio theme only — which controls the audio control bar renders.
   * @default ['play', 'scrubber', 'time', 'volume', 'playbackRate']
   */
  audioControls?: AudioThemeControlName[];
  /**
   * Audio theme only — which floating controls the chroming overlays on the
   * waveform. Pass `[]` to render no library overlay at all, e.g. when the
   * consumer draws its own (the asset cards do this so their audio chrome
   * matches the video stamp chroming).
   * @default ['playbackControls']
   */
  audioFloatingControls?: AudioThemeFloatingControlName[];
  /**
   * Stamp theme only — how the video fills its container (maps to the
   * library's `StampThemeScale`): `fit` letterboxes (object-fit: contain),
   * `fill` covers (object-fit: cover). Applied live via setThemeConfig.
   * @default 'fit'
   */
  stampScale?: 'fit' | 'fill';
}
