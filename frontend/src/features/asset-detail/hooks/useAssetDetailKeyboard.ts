/**
 * useAssetDetailKeyboard Hook
 *
 * Keyboard shortcuts for the asset detail page: panel toggles, asset
 * navigation, JKL shuttle transport (industry-standard NLE review semantics),
 * frame stepping, and the help overlay.
 *
 * Transport keys (J/K/L, Space, ,/.) act on the media player via the shuttle
 * callbacks; asset navigation lives on the arrow keys (Shift+Arrows seek).
 *
 * @requirements 12.1, 12.2, 12.3, 12.4, 12.6, 12.7, 12.8, 12.9, 12.10, 12.11, 17.3
 */

import { useEffect, useCallback, useState } from 'react';
import { useAssetDetailActions } from '../store/assetDetailStore';
import type { SelectableLayoutPreset } from '../store/layout-presets';

export interface KeyboardShortcut {
  key: string;
  description: string;
  category: 'navigation' | 'playback' | 'panels' | 'general';
  modifiers?: ('ctrl' | 'shift' | 'alt' | 'meta')[];
}

/**
 * All available keyboard shortcuts
 */
export const KEYBOARD_SHORTCUTS: KeyboardShortcut[] = [
  // Panel shortcuts
  { key: '[', description: 'Toggle left panel', category: 'panels' },
  { key: ']', description: 'Toggle right panel', category: 'panels' },

  // Layout presets — the same three the header switcher offers. Listed here so
  // the `?` overlay teaches them; the icons carry them in their tooltips too.
  { key: '1', description: 'Layout: balanced', category: 'panels' },
  { key: '2', description: 'Layout: metadata focus', category: 'panels' },
  { key: '3', description: 'Layout: theater', category: 'panels' },

  // Navigation shortcuts
  { key: 'ArrowLeft', description: 'Previous asset', category: 'navigation' },
  { key: 'ArrowRight', description: 'Next asset', category: 'navigation' },

  // Playback shortcuts (JKL shuttle transport)
  { key: ' ', description: 'Play/Pause (stops reverse shuttle)', category: 'playback' },
  { key: 'k', description: 'Play/Pause (stops reverse shuttle)', category: 'playback' },
  { key: 'j', description: 'Shuttle slower / reverse', category: 'playback' },
  { key: 'l', description: 'Shuttle faster / forward', category: 'playback' },
  { key: ',', description: 'Step one frame backward', category: 'playback' },
  { key: '.', description: 'Step one frame forward', category: 'playback' },
  { key: 'f', description: 'Toggle fullscreen', category: 'playback' },
  { key: 'm', description: 'Toggle mute', category: 'playback' },
  { key: 'ArrowLeft', description: 'Seek backward 5s', category: 'playback', modifiers: ['shift'] },
  { key: 'ArrowRight', description: 'Seek forward 5s', category: 'playback', modifiers: ['shift'] },

  // General shortcuts
  { key: '?', description: 'Show keyboard shortcuts', category: 'general' },
  { key: 'Escape', description: 'Close overlay/cancel edit', category: 'general' },
];

/**
 * The player's keys on a video, where Omakase's own shortcuts drive the player
 * (`shared/player/inPlayerControls`).
 *
 * Omakase's defaults, unmodified, for the components in the shortcut-only bar. The page
 * binds none of these keys then, so each press reaches exactly one handler. Listed here
 * only for the `?` overlay: the library owns the behaviour, and `KEYBOARD_SHORTCUTS`'
 * playback rows do not apply.
 */
export const OMAKASE_PLAYER_SHORTCUTS: KeyboardShortcut[] = [
  { key: ' ', description: 'Play/Pause', category: 'playback' },
  { key: 'k', description: 'Pause and reset speed to 1x', category: 'playback' },
  { key: 'ArrowLeft', description: 'Step one frame backward', category: 'playback' },
  { key: 'ArrowRight', description: 'Step one frame forward', category: 'playback' },
  {
    key: 'ArrowLeft',
    description: 'Step ten frames backward',
    category: 'playback',
    modifiers: ['shift'],
  },
  {
    key: 'ArrowRight',
    description: 'Step ten frames forward',
    category: 'playback',
    modifiers: ['shift'],
  },
  {
    key: 'ArrowLeft',
    description: 'Rewind and play (⌘ on macOS)',
    category: 'playback',
    modifiers: ['ctrl'],
  },
  {
    key: 'ArrowRight',
    description: 'Play and rewind (⌘ on macOS)',
    category: 'playback',
    modifiers: ['ctrl'],
  },
  { key: 'Home', description: 'Go to start (Fn+← on macOS)', category: 'playback' },
  { key: 'End', description: 'Go to end (Fn+→ on macOS)', category: 'playback' },
  { key: 'l', description: 'Slower playback speed', category: 'playback' },
  { key: 'l', description: 'Faster playback speed', category: 'playback', modifiers: ['shift'] },
  { key: 's', description: 'Mute/Unmute', category: 'playback' },
  { key: '\\', description: 'Volume down', category: 'playback' },
  { key: '\\', description: 'Volume up', category: 'playback', modifiers: ['shift'] },
  { key: 'd', description: 'Captions on/off', category: 'playback' },
  { key: 'b', description: 'Timecode over the video on/off', category: 'playback' },
  { key: 'f', description: 'Toggle fullscreen', category: 'playback' },
];

/**
 * The shortcuts that apply to a page: when the Omakase player owns its keys, the page's
 * own transport keys and the ←/→ asset navigation (which would collide with frame
 * stepping) give way to `OMAKASE_PLAYER_SHORTCUTS`.
 */
export function shortcutsFor(playerOwnsKeys: boolean): KeyboardShortcut[] {
  if (!playerOwnsKeys) return KEYBOARD_SHORTCUTS;
  return [
    ...KEYBOARD_SHORTCUTS.filter(
      (shortcut) => shortcut.category === 'panels' || shortcut.category === 'general'
    ),
    ...OMAKASE_PLAYER_SHORTCUTS,
  ];
}

export interface UseAssetDetailKeyboardOptions {
  /** Whether keyboard shortcuts are enabled */
  enabled?: boolean;
  /** Callback when previous asset navigation is triggered */
  onNavigatePrevious?: () => void;
  /** Callback when next asset navigation is triggered */
  onNavigateNext?: () => void;
  /** Space/K — stop a reverse shuttle, else toggle play/pause */
  onToggleTransport?: () => void;
  /** J/L — step the shuttle speed down (-1) / up (+1) */
  onShuttle?: (dir: 1 | -1) => void;
  /** ,/. — step one frame backward (-1) / forward (+1) */
  onStepFrame?: (dir: 1 | -1) => void;
  /** Callback for fullscreen toggle */
  onFullscreenToggle?: () => void;
  /** Callback for mute toggle */
  onMuteToggle?: () => void;
  /** Callback for relative seek (delta in seconds) */
  onSeek?: (delta: number) => void;
  /** Callback when escape is pressed */
  onEscape?: () => void;
  /**
   * Apply a layout preset (keys 1/2/3).
   *
   * A callback rather than calling the store action directly, because applying a
   * fraction-based preset needs the measured row width — which only the page
   * holds. Keeping that dependency out of this hook keeps it a pure key mapper.
   */
  onSelectLayoutPreset?: (preset: SelectableLayoutPreset) => void;
  /**
   * The player handles its own keys (Omakase's shortcuts, on a video).
   *
   * The page then binds no player key — Space, J/K/L, ,/., F, M, Shift+←/→ — and not
   * ←/→ either: Omakase steps frames on them, and binding asset navigation there too
   * would make one press step a frame AND leave the asset. Asset navigation stays on
   * the header's previous/next buttons. Panel, layout and help keys are unaffected.
   */
  playerOwnsKeys?: boolean;
}

export interface UseAssetDetailKeyboardReturn {
  /** Whether the shortcuts overlay is visible */
  showShortcutsOverlay: boolean;
  /** Toggle the shortcuts overlay */
  toggleShortcutsOverlay: () => void;
  /** Close the shortcuts overlay */
  closeShortcutsOverlay: () => void;
  /** All available shortcuts */
  shortcuts: KeyboardShortcut[];
}

/** Keys this hook binds for the player (and ←/→ navigation), yielded when the player owns them. */
const PLAYER_KEYS = new Set([
  ' ',
  'j',
  'J',
  'k',
  'K',
  'l',
  'L',
  ',',
  '.',
  'f',
  'F',
  'm',
  'M',
  'ArrowLeft',
  'ArrowRight',
]);

/**
 * Hook for managing keyboard shortcuts on the asset detail page
 */
export function useAssetDetailKeyboard({
  enabled = true,
  onNavigatePrevious,
  onNavigateNext,
  onToggleTransport,
  onShuttle,
  onStepFrame,
  onFullscreenToggle,
  onMuteToggle,
  onSeek,
  onEscape,
  onSelectLayoutPreset,
  playerOwnsKeys = false,
}: UseAssetDetailKeyboardOptions = {}): UseAssetDetailKeyboardReturn {
  const [showShortcutsOverlay, setShowShortcutsOverlay] = useState(false);
  const actions = useAssetDetailActions();

  const toggleShortcutsOverlay = useCallback(() => {
    setShowShortcutsOverlay((prev) => !prev);
  }, []);

  const closeShortcutsOverlay = useCallback(() => {
    setShowShortcutsOverlay(false);
  }, []);

  const handleKeyDown = useCallback(
    (event: KeyboardEvent) => {
      if (!enabled) return;

      // Don't handle shortcuts when typing in input fields
      const target = event.target as HTMLElement;
      if (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.isContentEditable) {
        // Only handle Escape in input fields
        if (event.key === 'Escape') {
          target.blur();
          onEscape?.();
        }
        return;
      }

      const hasModifier = event.ctrlKey || event.metaKey || event.altKey;
      const hasShift = event.shiftKey;

      // Every player key belongs to the player when it handles its own (see the option).
      if (playerOwnsKeys && PLAYER_KEYS.has(event.key)) return;

      switch (event.key) {
        // Panel toggles
        case '[':
          if (!hasModifier) {
            event.preventDefault();
            actions.toggleLeftPanel();
          }
          break;

        case ']':
          if (!hasModifier) {
            event.preventDefault();
            actions.toggleRightPanel();
          }
          break;

        // Layout presets. Bare digits, matching this page's existing bare-key
        // style (`[`, `]`, JKL) — and guarded on modifiers so browser tab
        // switching (⌘1/⌥1) is untouched.
        case '1':
        case '2':
        case '3':
          if (!hasModifier && !hasShift && onSelectLayoutPreset) {
            event.preventDefault();
            const byKey = { '1': 'balanced', '2': 'metadata', '3': 'theater' } as const;
            onSelectLayoutPreset(byKey[event.key]);
          }
          break;

        // Transport — JKL shuttle
        case 'j':
        case 'J':
          if (!hasModifier) {
            event.preventDefault();
            onShuttle?.(-1);
          }
          break;

        case 'l':
        case 'L':
          if (!hasModifier) {
            event.preventDefault();
            onShuttle?.(1);
          }
          break;

        case ' ':
        case 'k':
        case 'K':
          if (!hasModifier) {
            event.preventDefault();
            onToggleTransport?.();
          }
          break;

        // Frame stepping
        case ',':
          if (!hasModifier) {
            event.preventDefault();
            onStepFrame?.(-1);
          }
          break;

        case '.':
          if (!hasModifier) {
            event.preventDefault();
            onStepFrame?.(1);
          }
          break;

        // Navigation / seek
        case 'ArrowLeft':
          if (!hasModifier) {
            event.preventDefault();
            if (hasShift) {
              // Seek backward 5 seconds
              onSeek?.(-5);
            } else {
              // Navigate to previous asset
              onNavigatePrevious?.();
            }
          }
          break;

        case 'ArrowRight':
          if (!hasModifier) {
            event.preventDefault();
            if (hasShift) {
              // Seek forward 5 seconds
              onSeek?.(5);
            } else {
              // Navigate to next asset
              onNavigateNext?.();
            }
          }
          break;

        // Playback toggles
        case 'f':
        case 'F':
          if (!hasModifier) {
            event.preventDefault();
            onFullscreenToggle?.();
          }
          break;

        case 'm':
        case 'M':
          if (!hasModifier) {
            event.preventDefault();
            onMuteToggle?.();
          }
          break;

        // General
        case '?':
          event.preventDefault();
          toggleShortcutsOverlay();
          break;

        case 'Escape':
          if (showShortcutsOverlay) {
            event.preventDefault();
            closeShortcutsOverlay();
          } else {
            onEscape?.();
          }
          break;
      }
    },
    [
      enabled,
      actions,
      onNavigatePrevious,
      onNavigateNext,
      onToggleTransport,
      onShuttle,
      onStepFrame,
      onFullscreenToggle,
      onMuteToggle,
      onSeek,
      onEscape,
      onSelectLayoutPreset,
      playerOwnsKeys,
      showShortcutsOverlay,
      toggleShortcutsOverlay,
      closeShortcutsOverlay,
    ]
  );

  useEffect(() => {
    if (enabled) {
      document.addEventListener('keydown', handleKeyDown);
      return () => document.removeEventListener('keydown', handleKeyDown);
    }
  }, [handleKeyDown, enabled]);

  return {
    showShortcutsOverlay,
    toggleShortcutsOverlay,
    closeShortcutsOverlay,
    shortcuts: shortcutsFor(playerOwnsKeys),
  };
}
