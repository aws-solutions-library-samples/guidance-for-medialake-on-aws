/**
 * The global shortcut registry.
 *
 * It exists because `⌘K` was bound twice by two independent `keydown` listeners —
 * `useCommandPalette` toggled the palette while `SearchInput` focused the top-bar input — so
 * both ran on every press and which one the user perceived depended on effect order. A listener
 * cannot know what another listener already claimed; a registry can, and says so.
 *
 * The two assertions that carry this file: one chord runs one handler, and an unmodified chord
 * does not fire while the user is typing.
 */

import { afterEach, describe, expect, it, vi } from 'vitest';
import { renderHook } from '@testing-library/react';
import {
  __resetShortcutsForTest,
  registeredShortcuts,
  useGlobalShortcut,
  type ShortcutSpec,
} from '../useGlobalShortcuts';

afterEach(() => {
  __resetShortcutsForTest();
  document.body.innerHTML = '';
});

type PressOptions = {
  target?: Element;
  metaKey?: boolean;
  ctrlKey?: boolean;
  isComposing?: boolean;
};

function press(key: string, over: PressOptions = {}) {
  const { target, ...init } = over;
  const event = new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true, ...init });
  (target ?? document.body).dispatchEvent(event);
  return event;
}

function mount(...specs: ShortcutSpec[]) {
  return renderHook(() => specs.forEach((s) => useGlobalShortcut(s)));
}

describe('dispatch', () => {
  it('runs the handler for a modified chord', () => {
    const handler = vi.fn();
    mount({ key: 'k', mod: true, allowInInput: true, description: 'palette', handler });
    press('k', { metaKey: true });
    expect(handler).toHaveBeenCalledOnce();
  });

  it('accepts Ctrl as well as Meta, so the chord works on every platform', () => {
    const handler = vi.fn();
    mount({ key: 'k', mod: true, allowInInput: true, description: 'palette', handler });
    press('k', { ctrlKey: true });
    expect(handler).toHaveBeenCalledOnce();
  });

  it('claims the event so the browser default does not also fire', () => {
    mount({ key: 'k', mod: true, allowInInput: true, description: 'p', handler: vi.fn() });
    expect(press('k', { metaKey: true }).defaultPrevented).toBe(true);
  });

  it('leaves an unregistered chord alone', () => {
    mount({ key: 'k', mod: true, allowInInput: true, description: 'p', handler: vi.fn() });
    expect(press('j', { metaKey: true }).defaultPrevented).toBe(false);
  });

  it('does not fire a modified chord when the modifier is absent', () => {
    const handler = vi.fn();
    mount({ key: 'k', mod: true, allowInInput: true, description: 'p', handler });
    press('k');
    expect(handler).not.toHaveBeenCalled();
  });

  it('does not fire an unmodified chord when a modifier is held', () => {
    const handler = vi.fn();
    mount({ key: '/', description: 'focus search', handler });
    press('/', { metaKey: true });
    expect(handler).not.toHaveBeenCalled();
  });

  it('matches the key case-insensitively', () => {
    const handler = vi.fn();
    mount({ key: 'k', mod: true, allowInInput: true, description: 'p', handler });
    press('K', { metaKey: true });
    expect(handler).toHaveBeenCalledOnce();
  });

  it('ignores keys emitted mid-IME-composition', () => {
    const handler = vi.fn();
    mount({ key: 'k', mod: true, allowInInput: true, description: 'p', handler });
    press('k', { metaKey: true, isComposing: true });
    expect(handler).not.toHaveBeenCalled();
  });
});

describe('two chords cannot collide silently', () => {
  it('runs ONE handler when two components register different chords', () => {
    // The shape of the original bug, now expressible only as two DIFFERENT chords.
    const palette = vi.fn();
    const focusSearch = vi.fn();
    mount(
      { key: 'k', mod: true, allowInInput: true, description: 'palette', handler: palette },
      { key: '/', description: 'focus search', handler: focusSearch }
    );

    press('k', { metaKey: true });
    expect(palette).toHaveBeenCalledOnce();
    expect(focusSearch).not.toHaveBeenCalled();

    press('/');
    expect(focusSearch).toHaveBeenCalledOnce();
    expect(palette).toHaveBeenCalledOnce();
  });

  it('reports a second claim on one chord instead of double-binding it', () => {
    const error = vi.spyOn(console, 'error').mockImplementation(() => {});
    mount(
      { key: 'k', mod: true, allowInInput: true, description: 'palette', handler: vi.fn() },
      { key: 'k', mod: true, allowInInput: true, description: 'focus search', handler: vi.fn() }
    );
    expect(error).toHaveBeenCalledWith(expect.stringContaining('already registered'));
    error.mockRestore();
  });
});

describe('typing is never intercepted', () => {
  it('refuses an unmodified chord while focus is in a text input', () => {
    // `/` inside the search bar must insert a character and open the slash menu, not be
    // swallowed by the shortcut that focuses the bar.
    const handler = vi.fn();
    mount({ key: '/', description: 'focus search', handler });
    const input = document.createElement('input');
    document.body.appendChild(input);
    press('/', { target: input });
    expect(handler).not.toHaveBeenCalled();
  });

  it('refuses one in a textarea and in a contenteditable too', () => {
    const handler = vi.fn();
    mount({ key: '/', description: 'focus search', handler });

    const textarea = document.createElement('textarea');
    document.body.appendChild(textarea);
    press('/', { target: textarea });

    const editable = document.createElement('div');
    editable.contentEditable = 'true';
    Object.defineProperty(editable, 'isContentEditable', { value: true });
    document.body.appendChild(editable);
    press('/', { target: editable });

    expect(handler).not.toHaveBeenCalled();
  });

  it('allows an opted-in chord from inside an input — the point of a global palette', () => {
    const handler = vi.fn();
    mount({ key: 'k', mod: true, allowInInput: true, description: 'palette', handler });
    const input = document.createElement('input');
    document.body.appendChild(input);
    press('k', { metaKey: true, target: input });
    expect(handler).toHaveBeenCalledOnce();
  });
});

describe('lifecycle', () => {
  it('stops dispatching once the component unmounts', () => {
    const handler = vi.fn();
    const { unmount } = mount({ key: '/', description: 'focus search', handler });
    unmount();
    press('/');
    expect(handler).not.toHaveBeenCalled();
  });

  it('calls the latest handler, not the one from first render', () => {
    const first = vi.fn();
    const second = vi.fn();
    const { rerender } = renderHook(
      ({ handler }: { handler: () => void }) =>
        useGlobalShortcut({ key: '/', description: 'focus search', handler }),
      { initialProps: { handler: first } }
    );
    rerender({ handler: second });
    press('/');
    expect(first).not.toHaveBeenCalled();
    expect(second).toHaveBeenCalledOnce();
  });

  it('exposes registrations for a help sheet', () => {
    mount(
      {
        key: 'k',
        mod: true,
        allowInInput: true,
        description: 'Open the command palette',
        handler: vi.fn(),
      },
      { key: '/', description: 'Focus the search bar', handler: vi.fn() }
    );
    expect(registeredShortcuts().map((s) => s.description)).toEqual([
      'Focus the search bar',
      'Open the command palette',
    ]);
  });
});
