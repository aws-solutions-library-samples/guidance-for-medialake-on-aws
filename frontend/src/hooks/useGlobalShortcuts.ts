/**
 * One `keydown` listener for app-wide shortcuts, with conflict detection.
 *
 * ## The bug this exists to fix
 *
 * `⌘K` was bound **twice**, by two independent `keydown` listeners: `useCommandPalette`
 * toggled the palette, and `SearchInput` separately focused the top-bar input. Both fired on
 * every press, so which outcome the user perceived depended on effect order — and the research
 * convention the two were reaching for is explicit that they are *different surfaces*: `⌘K` is
 * the global palette (a modal that blends navigation, actions and content), while the search
 * bar is an in-context composer.
 *
 * Eight-plus ad-hoc `document`/`window` listeners exist across the app (theme, review triage,
 * asset detail, header actions, identity panel, node version picker, OSD viewer). This registry
 * is deliberately adoptable **incrementally**: it starts with the two that actually collided,
 * and the next chord that wants to be global registers here rather than adding a ninth
 * listener. What it buys immediately is that a second claim on one chord is a loud
 * development-time error instead of a silent race.
 *
 * ## Why a registry rather than one more careful listener
 *
 * A listener cannot know what another listener already claimed. A registry can, and says so.
 *
 * ## Typing is never intercepted
 *
 * A shortcut with no modifier (`/`, `?`) must not fire while the user is typing, or it inserts
 * nothing and steals a character. `allowInInput` is opt-in for that reason, and defaults to
 * refusing — an unmodified chord that fires inside a text field is a bug in every case we have.
 */

import { useEffect } from 'react';

export interface ShortcutSpec {
  /** The key, as `KeyboardEvent.key`, compared case-insensitively (`k`, `/`, `Escape`). */
  key: string;
  /** Require ⌘ (mac) or Ctrl. Default `false`. */
  mod?: boolean;
  /** Require Shift. Default `false`. */
  shift?: boolean;
  /**
   * Fire even when focus is in a text field. Default `false`.
   *
   * Only sensible for modified chords: an unmodified shortcut that fires while typing steals
   * the character the user meant to insert.
   */
  allowInInput?: boolean;
  /** Human description, for a future help sheet and for the conflict message. */
  description: string;
  handler: () => void;
}

/** Canonical id for a chord, so two claims on the same one can be detected. */
function chordId(spec: ShortcutSpec): string {
  return [spec.mod ? 'mod' : '', spec.shift ? 'shift' : '', spec.key.toLowerCase()]
    .filter(Boolean)
    .join('+');
}

const registry = new Map<string, ShortcutSpec>();
let listening = false;

function isTypingTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  if (target.isContentEditable) return true;
  const tag = target.tagName;
  return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT';
}

function onKeyDown(event: KeyboardEvent) {
  // A chord already claimed by the focused widget is not ours to steal — an IME composition
  // in particular emits keys that mean something else entirely.
  if (event.isComposing) return;

  const mod = event.metaKey || event.ctrlKey;
  const id = [mod ? 'mod' : '', event.shiftKey ? 'shift' : '', event.key.toLowerCase()]
    .filter(Boolean)
    .join('+');
  const spec = registry.get(id);
  if (!spec) return;
  if (!spec.allowInInput && isTypingTarget(event.target)) return;

  event.preventDefault();
  spec.handler();
}

function ensureListening() {
  if (listening) return;
  document.addEventListener('keydown', onKeyDown);
  listening = true;
}

function stopIfIdle() {
  if (registry.size > 0 || !listening) return;
  document.removeEventListener('keydown', onKeyDown);
  listening = false;
}

/**
 * Register one global shortcut for the lifetime of the calling component.
 *
 * The handler is read through the registry entry on each press, and the entry is refreshed on
 * every render, so a handler closing over fresh props does not need to be stable.
 */
export function useGlobalShortcut(spec: ShortcutSpec): void {
  const id = chordId(spec);

  // Refresh the entry every render so `handler` is never stale. Doing this in an effect keyed
  // on the handler would re-register on every render anyway, for no added safety.
  useEffect(() => {
    const existing = registry.get(id);
    if (existing && existing.description !== spec.description) {
      // Loud, and only in development: two components claiming one chord is the exact defect
      // this module replaced, and it is invisible at runtime — both handlers simply run.
      if (import.meta.env.DEV) {
        // eslint-disable-next-line no-console
        console.error(
          `[useGlobalShortcut] "${id}" is already registered for "${existing.description}"; ` +
            `"${spec.description}" would silently double-bind it. Pick a different chord.`
        );
      }
    }
    registry.set(id, spec);
    ensureListening();
    return () => {
      // Only withdraw the entry if it is still ours; a remount ordering that registered a
      // replacement first must not have its entry deleted by the outgoing component.
      if (registry.get(id) === spec) {
        registry.delete(id);
        stopIfIdle();
      }
    };
  });
}

/** Every registered shortcut, for a help sheet. Sorted for a stable rendering. */
export function registeredShortcuts(): ShortcutSpec[] {
  return [...registry.values()].sort((a, b) => a.description.localeCompare(b.description));
}

/** Test seam: drop every registration and detach the listener. */
export function __resetShortcutsForTest(): void {
  registry.clear();
  stopIfIdle();
}
