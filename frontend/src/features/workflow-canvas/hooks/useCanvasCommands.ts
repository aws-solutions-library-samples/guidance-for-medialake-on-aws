/**
 * useCanvasCommands — the canvas's editing commands and the keyboard that
 * drives them.
 *
 * One place defines what "duplicate" or "nudge" means; the toolbar, the node
 * context menu and the hotkeys all call the same functions, so the three
 * surfaces cannot drift apart. The hook returns the command set; the keyboard
 * binding is opt-in (`bindKeyboard`) because the replay canvas wants neither.
 *
 * Keyboard map (⌘ on macOS, Ctrl elsewhere):
 *   ⌘Z            undo                 ⌘⇧Z / Ctrl+Y   redo
 *   ⌘C / ⌘V       copy / paste         ⌘D             duplicate selection
 *   ⌘A            select all           Esc            clear selection
 *   ← ↑ → ↓       nudge 16px (grid)    ⇧ + arrow      nudge 64px
 *   Enter         open settings of the single selected node
 *   ⇧L            tidy (auto-layout), when the host provides it
 *   Delete/⌫      (React Flow's own deleteKeyCode — not bound here)
 *
 * Keys are ignored while focus is in a text field, a contenteditable, or a
 * dialog, so typing a node name or a parameter never moves the graph.
 */

import { useCallback, useEffect, useMemo } from 'react';
import { useReactFlow, useStoreApi, type Node, type Edge } from '@xyflow/react';
import { useWorkflowStore } from '../store';
import type { WorkflowNode } from '../utils/connectionValidator';
import {
  extractSubgraph,
  materialise,
  readClipboard,
  writeClipboard,
  PASTE_OFFSET,
} from '../utils/clipboard';
import { effectiveAlias } from '../utils/reAlias';

/** Matches the canvas `snapGrid`. */
export const NUDGE_STEP = 16;
export const NUDGE_STEP_LARGE = 64;

/** The `data-canvas-search` attribute the palette puts on its search input.
 *  `/` is the APP's global search shortcut, so the canvas does not bind it;
 *  `focusPaletteSearch` remains for the toolbar/context-menu to call. */
export const PALETTE_SEARCH_ATTR = 'data-canvas-search';

export interface CanvasCommandsOptions {
  /** Open the settings dialog for one node instance. */
  openSettings?: (instanceId: string) => void;
  /** Bind the keyboard map to `window`. Default false. */
  bindKeyboard?: boolean;
  /** When true every editing command is a no-op (canvas lock, read-only). */
  disabled?: boolean;
  /** Auto-layout the graph (the toolbar's Network button); bound to ⇧L. */
  tidy?: () => void;
}

export interface CanvasCommands {
  undo: () => void;
  redo: () => void;
  copy: (ids?: string[]) => number;
  paste: () => number;
  duplicate: (ids?: string[]) => number;
  remove: (ids?: string[]) => void;
  selectAll: () => void;
  clearSelection: () => void;
  nudge: (dx: number, dy: number, ids?: string[]) => void;
  openSettingsFor: (id?: string) => void;
  focusPaletteSearch: () => void;
  selectedIds: () => string[];
}

function isTypingTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  if (target.isContentEditable) return true;
  const tag = target.tagName;
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return true;
  // Anything inside a dialog (settings modal, confirm) owns its own keys.
  return target.closest('[role="dialog"], [role="alertdialog"]') !== null;
}

export function useCanvasCommands(opts: CanvasCommandsOptions = {}): CanvasCommands {
  const { openSettings, bindKeyboard = false, disabled = false, tidy } = opts;
  const rf = useReactFlow();
  const rfStore = useStoreApi();

  const selectedIds = useCallback(
    () =>
      useWorkflowStore
        .getState()
        .nodes.filter((n) => (n as Node).selected)
        .map((n) => n.id),
    []
  );

  const undo = useCallback(() => {
    if (disabled) return;
    useWorkflowStore.getState().actions.undo();
  }, [disabled]);

  const redo = useCallback(() => {
    if (disabled) return;
    useWorkflowStore.getState().actions.redo();
  }, [disabled]);

  const copy = useCallback(
    (ids?: string[]) => {
      const { nodes, edges } = useWorkflowStore.getState();
      const target = ids ?? selectedIds();
      if (target.length === 0) return 0;
      writeClipboard(extractSubgraph(nodes as WorkflowNode[], edges, target));
      return target.length;
    },
    [selectedIds]
  );

  const paste = useCallback(() => {
    if (disabled) return 0;
    const clip = readClipboard();
    if (!clip || clip.nodes.length === 0) return 0;
    const { nodes, actions } = useWorkflowStore.getState();
    // Same canvas as the copy → offset so it does not stack on the original;
    // another canvas → keep the authored positions (the graph reads as it did).
    const sameCanvas = clip.nodes.some((c) => nodes.some((n) => n.id === c.id));
    const { nodes: added, edges: addedEdges } = materialise(clip, {
      existingLabels: nodes.map((n) => n.data.label),
      existingAliases: nodes.map((n) => effectiveAlias(n.data)),
      offset: sameCanvas ? { x: PASTE_OFFSET, y: PASTE_OFFSET } : { x: 0, y: 0 },
    });
    actions.addSubgraph(added, addedEdges);
    return added.length;
  }, [disabled]);

  const duplicate = useCallback(
    (ids?: string[]) => {
      if (disabled) return 0;
      const { nodes, edges, actions } = useWorkflowStore.getState();
      const target = ids ?? selectedIds();
      if (target.length === 0) return 0;
      const clip = extractSubgraph(nodes as WorkflowNode[], edges, target);
      const { nodes: added, edges: addedEdges } = materialise(clip, {
        existingLabels: nodes.map((n) => n.data.label),
        existingAliases: nodes.map((n) => effectiveAlias(n.data)),
      });
      actions.addSubgraph(added, addedEdges);
      return added.length;
    },
    [disabled, selectedIds]
  );

  const remove = useCallback(
    (ids?: string[]) => {
      if (disabled) return;
      const target = ids ?? selectedIds();
      if (target.length === 0) return;
      // Through React Flow so edges to the removed nodes go too and the
      // `remove` change stream checkpoints exactly as the Delete key does.
      void rf.deleteElements({ nodes: target.map((id) => ({ id })) });
    },
    [disabled, rf, selectedIds]
  );

  const selectAll = useCallback(() => {
    const ids = useWorkflowStore.getState().nodes.map((n) => n.id);
    rfStore.getState().addSelectedNodes(ids);
  }, [rfStore]);

  const clearSelection = useCallback(() => {
    rfStore.getState().unselectNodesAndEdges();
  }, [rfStore]);

  const nudge = useCallback(
    (dx: number, dy: number, ids?: string[]) => {
      if (disabled) return;
      const target = new Set(ids ?? selectedIds());
      if (target.size === 0) return;
      const { nodes, actions } = useWorkflowStore.getState();
      actions.checkpoint();
      actions.setNodes(
        nodes.map((n) =>
          target.has(n.id) ? { ...n, position: { x: n.position.x + dx, y: n.position.y + dy } } : n
        ) as WorkflowNode[]
      );
    },
    [disabled, selectedIds]
  );

  const openSettingsFor = useCallback(
    (id?: string) => {
      const target = id ?? (selectedIds().length === 1 ? selectedIds()[0] : undefined);
      if (target && openSettings) openSettings(target);
    },
    [openSettings, selectedIds]
  );

  const focusPaletteSearch = useCallback(() => {
    const el = document.querySelector<HTMLInputElement>(`input[${PALETTE_SEARCH_ATTR}]`);
    el?.focus();
    el?.select();
  }, []);

  const commands = useMemo<CanvasCommands>(
    () => ({
      undo,
      redo,
      copy,
      paste,
      duplicate,
      remove,
      selectAll,
      clearSelection,
      nudge,
      openSettingsFor,
      focusPaletteSearch,
      selectedIds,
    }),
    [
      undo,
      redo,
      copy,
      paste,
      duplicate,
      remove,
      selectAll,
      clearSelection,
      nudge,
      openSettingsFor,
      focusPaletteSearch,
      selectedIds,
    ]
  );

  useEffect(() => {
    if (!bindKeyboard) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (isTypingTarget(e.target)) return;
      const mod = e.metaKey || e.ctrlKey;
      const key = e.key;

      if (mod && !e.altKey) {
        const lower = key.toLowerCase();
        if (lower === 'z') {
          e.preventDefault();
          if (e.shiftKey) commands.redo();
          else commands.undo();
          return;
        }
        if (lower === 'y' && !e.metaKey) {
          e.preventDefault();
          commands.redo();
          return;
        }
        if (lower === 'c' && !e.shiftKey) {
          if (commands.copy() > 0) e.preventDefault();
          return;
        }
        if (lower === 'v' && !e.shiftKey) {
          if (commands.paste() > 0) e.preventDefault();
          return;
        }
        if (lower === 'd' && !e.shiftKey) {
          e.preventDefault();
          commands.duplicate();
          return;
        }
        if (lower === 'a' && !e.shiftKey) {
          e.preventDefault();
          commands.selectAll();
          return;
        }
        return;
      }

      if (key === 'Escape') {
        commands.clearSelection();
        return;
      }
      if (key === 'Enter' && !e.shiftKey) {
        if (commands.selectedIds().length === 1) {
          e.preventDefault();
          commands.openSettingsFor();
        }
        return;
      }
      if ((key === 'L' || key === 'l') && e.shiftKey && tidy && !disabled) {
        e.preventDefault();
        tidy();
        return;
      }
      const step = e.shiftKey ? NUDGE_STEP_LARGE : NUDGE_STEP;
      const arrows: Record<string, [number, number]> = {
        ArrowLeft: [-step, 0],
        ArrowRight: [step, 0],
        ArrowUp: [0, -step],
        ArrowDown: [0, step],
      };
      const delta = arrows[key];
      if (delta && commands.selectedIds().length > 0) {
        e.preventDefault();
        commands.nudge(delta[0], delta[1]);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [bindKeyboard, commands, tidy, disabled]);

  return commands;
}

/** Edges whose both ends are in `ids` — exported for the context menu's copy count. */
export function innerEdges(edges: Edge[], ids: readonly string[]): Edge[] {
  const set = new Set(ids);
  return edges.filter((e) => set.has(e.source) && set.has(e.target));
}
