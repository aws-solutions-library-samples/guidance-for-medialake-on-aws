/**
 * useEditorKeyboardShortcuts
 *
 * Premiere-style keyboard shortcuts for the video editor. This hook is a *pure
 * key mapper*: every binding invokes an action that already exists on the
 * editor runtime (transport, split, delete, undo/redo, go to start/end). It
 * adds no new editing behaviour of its own — it only makes the existing
 * transport-bar / timeline actions reachable from the keyboard.
 *
 * State is read live from the runtime inside the handler (never captured in a
 * closure), so the same document-level listener stays correct as the playhead
 * and selection change without re-subscribing.
 *
 * Mounted once by {@link EditorStage}, so both the asset-detail editor and the
 * standalone editor get the same shortcuts.
 */

import { useCallback, useEffect } from 'react';
import { getActiveVideoClipAt, type EditorRuntime } from '../lib';

export interface EditorShortcut {
  /** Human-readable key combo, e.g. "Space", "⌘/Ctrl+K". */
  combo: string;
  /** Description of the existing action it triggers. */
  description: string;
}

/**
 * The bindings this hook installs, documented for reference and for any UI that
 * wants to list them. Each maps to an action that already exists in the editor.
 */
export const EDITOR_SHORTCUTS: EditorShortcut[] = [
  { combo: 'Space / K', description: 'Play / pause' },
  { combo: 'L', description: 'Play' },
  { combo: 'Home', description: 'Go to start' },
  { combo: 'End', description: 'Go to end' },
  { combo: 'S, ⌘/Ctrl+K', description: 'Split at playhead' },
  { combo: 'Delete / Backspace', description: 'Delete selected clips' },
  { combo: 'Shift/Alt+Delete', description: 'Ripple delete selected clips' },
  { combo: '⌘/Ctrl+Z', description: 'Undo' },
  { combo: '⌘/Ctrl+Shift+Z, ⌘/Ctrl+Y', description: 'Redo' },
];

export interface UseEditorKeyboardShortcutsOptions {
  /** Whether shortcuts are active. Defaults to true. */
  enabled?: boolean;
}

/** A target we should never hijack keystrokes from (form fields, native controls). */
function isEditableTarget(target: EventTarget | null): boolean {
  const el = target as HTMLElement | null;
  if (!el) return false;
  const tag = el.tagName;
  return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || el.isContentEditable === true;
}

/** Split the clip under the playhead, if any (existing split-clip command). */
function splitAtPlayhead(runtime: EditorRuntime): void {
  const { doc, playheadMs } = runtime.store.getState();
  const clip = getActiveVideoClipAt(doc, playheadMs);
  if (clip) runtime.store.dispatch({ type: 'split-clip', clipId: clip.id, atMs: playheadMs });
}

/** Delete every selected clip, then clear the selection (existing commands). */
function deleteSelection(runtime: EditorRuntime, ripple: boolean): void {
  const { doc, selection } = runtime.store.getState();
  if (selection.length === 0) return;
  for (const id of selection) {
    if (doc.clips[id]) runtime.store.dispatch({ type: 'delete-clip', clipId: id, ripple });
  }
  runtime.store.dispatch({ type: 'set-selection', ids: [] });
}

/**
 * Wire Premiere-style keyboard shortcuts to the editor runtime's existing
 * actions. All bindings guard against modifier collisions with the browser and
 * are ignored while a form field or native control is focused.
 */
export function useEditorKeyboardShortcuts(
  runtime: EditorRuntime,
  { enabled = true }: UseEditorKeyboardShortcutsOptions = {}
): void {
  const handleKeyDown = useCallback(
    (event: KeyboardEvent) => {
      if (!enabled) return;
      if (isEditableTarget(event.target)) return;

      // Space/Enter on a focused button already triggers that button; don't
      // double-fire the transport toggle on top of it.
      const targetTag = (event.target as HTMLElement | null)?.tagName;
      if (targetTag === 'BUTTON' && (event.key === ' ' || event.key === 'Enter')) return;

      const primary = event.metaKey || event.ctrlKey; // ⌘ on macOS, Ctrl elsewhere
      const key = event.key.toLowerCase();
      const { store, preview } = runtime;

      switch (key) {
        // --- Transport ------------------------------------------------------
        case ' ': // Space — play/pause toggle
        case 'spacebar': // legacy key name
          if (primary || event.altKey) return;
          event.preventDefault();
          if (preview.getState().status === 'playing') preview.pause();
          else void preview.play();
          return;

        case 'k': // Pause (Premiere JKL); ⌘/Ctrl+K splits at the playhead.
          if (event.altKey) return;
          event.preventDefault();
          if (primary) splitAtPlayhead(runtime);
          else preview.pause();
          return;

        case 'l': // Play (Premiere JKL: L plays forward)
          if (primary || event.altKey) return;
          event.preventDefault();
          void preview.play();
          return;

        // --- Playhead navigation -------------------------------------------
        case 'home': // Go to start
          if (primary || event.altKey) return;
          event.preventDefault();
          runtime.seek(0);
          return;

        case 'end': // Go to end
          if (primary || event.altKey) return;
          event.preventDefault();
          runtime.seek(store.getState().doc.durationMs);
          return;

        // --- Editing --------------------------------------------------------
        case 's': // Split at playhead (bare S)
          if (primary || event.altKey || event.shiftKey) return;
          event.preventDefault();
          splitAtPlayhead(runtime);
          return;

        case 'delete':
        case 'backspace': {
          if (primary) return;
          event.preventDefault();
          // Premiere: Shift+Delete = ripple delete. The editor's prior timeline
          // handler used Alt for ripple, so honour both.
          deleteSelection(runtime, event.shiftKey || event.altKey);
          return;
        }

        // --- History --------------------------------------------------------
        case 'z': // ⌘/Ctrl+Z undo · ⌘/Ctrl+Shift+Z redo
          if (!primary) return;
          event.preventDefault();
          if (event.shiftKey) store.redo();
          else store.undo();
          return;

        case 'y': // ⌘/Ctrl+Y — redo (common on Windows)
          if (!primary) return;
          event.preventDefault();
          store.redo();
          return;

        default:
          return;
      }
    },
    [runtime, enabled]
  );

  useEffect(() => {
    if (!enabled) return;
    document.addEventListener('keydown', handleKeyDown);
    return () => document.removeEventListener('keydown', handleKeyDown);
  }, [handleKeyDown, enabled]);
}
