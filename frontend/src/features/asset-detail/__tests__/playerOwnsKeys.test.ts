/**
 * When Omakase's own shortcuts handle a video's player keys, the page binds none of
 * them — so a key press reaches exactly one handler — while its own panel, layout and
 * help keys keep working.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { renderHook, act } from '@testing-library/react';

const toggleLeftPanel = vi.fn();
const toggleRightPanel = vi.fn();
vi.mock('../store/assetDetailStore', () => ({
  useAssetDetailActions: () => ({ toggleLeftPanel, toggleRightPanel }),
}));

import {
  KEYBOARD_SHORTCUTS,
  OMAKASE_PLAYER_SHORTCUTS,
  shortcutsFor,
  useAssetDetailKeyboard,
} from '../hooks/useAssetDetailKeyboard';

type KeyInit = ConstructorParameters<typeof KeyboardEvent>[1];

function press(key: string, init: KeyInit = {}) {
  const event = new KeyboardEvent('keydown', { key, cancelable: true, ...init });
  act(() => {
    document.dispatchEvent(event);
  });
  return event;
}

function callbacks() {
  return {
    onNavigatePrevious: vi.fn(),
    onNavigateNext: vi.fn(),
    onToggleTransport: vi.fn(),
    onShuttle: vi.fn(),
    onStepFrame: vi.fn(),
    onFullscreenToggle: vi.fn(),
    onMuteToggle: vi.fn(),
    onSeek: vi.fn(),
    onSelectLayoutPreset: vi.fn(),
  };
}

const PLAYER_KEY_PRESSES: [string, KeyInit?][] = [
  [' '],
  ['k'],
  ['K'],
  ['j'],
  ['l'],
  ['L', { shiftKey: true }],
  [','],
  ['.'],
  ['f'],
  ['m'],
  ['ArrowLeft'],
  ['ArrowRight'],
  ['ArrowLeft', { shiftKey: true }],
  ['ArrowRight', { shiftKey: true }],
];

beforeEach(() => vi.clearAllMocks());

describe('useAssetDetailKeyboard with playerOwnsKeys', () => {
  it('binds no player key and leaves the event for the player', () => {
    const cb = callbacks();
    const { unmount } = renderHook(() => useAssetDetailKeyboard({ ...cb, playerOwnsKeys: true }));
    for (const [key, init] of PLAYER_KEY_PRESSES) {
      const event = press(key, init);
      // Not prevented: Omakase's capture-phase handler would skip a prevented event.
      expect(event.defaultPrevented, key).toBe(false);
    }
    for (const fn of Object.values(cb)) expect(fn).not.toHaveBeenCalled();
    unmount();
  });

  it('keeps the panel, layout and help keys', () => {
    const cb = callbacks();
    const { result, unmount } = renderHook(() =>
      useAssetDetailKeyboard({ ...cb, playerOwnsKeys: true })
    );
    press('[');
    press(']');
    press('2');
    expect(toggleLeftPanel).toHaveBeenCalledTimes(1);
    expect(toggleRightPanel).toHaveBeenCalledTimes(1);
    expect(cb.onSelectLayoutPreset).toHaveBeenCalledWith('metadata');
    press('?');
    expect(result.current.showShortcutsOverlay).toBe(true);
    unmount();
  });

  it('still handles every player key itself when the player does not own them', () => {
    const cb = callbacks();
    const { unmount } = renderHook(() => useAssetDetailKeyboard({ ...cb }));
    press(' ');
    press('j');
    press('.');
    press('f');
    press('m');
    press('ArrowRight');
    press('ArrowLeft', { shiftKey: true });
    expect(cb.onToggleTransport).toHaveBeenCalledTimes(1);
    expect(cb.onShuttle).toHaveBeenCalledWith(-1);
    expect(cb.onStepFrame).toHaveBeenCalledWith(1);
    expect(cb.onFullscreenToggle).toHaveBeenCalledTimes(1);
    expect(cb.onMuteToggle).toHaveBeenCalledTimes(1);
    expect(cb.onNavigateNext).toHaveBeenCalledTimes(1);
    expect(cb.onSeek).toHaveBeenCalledWith(-5);
    unmount();
  });
});

describe('shortcutsFor', () => {
  it('lists Omakase’s player keys in place of the page’s playback and navigation keys', () => {
    const list = shortcutsFor(true);
    expect(list.filter((s) => s.category === 'navigation')).toEqual([]);
    expect(list.filter((s) => s.category === 'playback')).toEqual(OMAKASE_PLAYER_SHORTCUTS);
    expect(list.some((s) => s.key === '[')).toBe(true);
    expect(list.some((s) => s.key === '?')).toBe(true);
  });

  it('is the page’s own list otherwise', () => {
    expect(shortcutsFor(false)).toBe(KEYBOARD_SHORTCUTS);
  });

  it('describes Omakase’s defaults for the controls the bar carries', () => {
    const keyOf = (s: { key: string; modifiers?: string[] }) =>
      `${(s.modifiers ?? []).join('+')}${s.modifiers?.length ? '+' : ''}${s.key}`;
    expect(OMAKASE_PLAYER_SHORTCUTS.map(keyOf)).toEqual(
      expect.arrayContaining([
        ' ',
        'k',
        'ArrowLeft',
        'shift+ArrowRight',
        'ctrl+ArrowLeft',
        'Home',
        'End',
        'l',
        'shift+l',
        's',
        '\\',
        'd',
        'b',
        'f',
      ])
    );
  });
});
