/**
 * Review workspace store.
 *
 * ONE Zustand store for the workspace's *ephemeral* UI state only — the active
 * annotation tool, tool colour, the last playback position emitted by the
 * viewer (one-way flow), the active segment id, and panel layout. It
 * holds **no server state**: reviews, annotations, comments and decisions are
 * all owned by TanStack Query.
 *
 * Follows the project store convention: the store instance is never exported
 * directly — consumers use atomic selector hooks and a single `useActions`
 * accessor (AGENTS.md rule 8).
 */

import { create } from 'zustand';

/** Annotation tools. `null` = pan/inspect mode (no tool armed). */
export type AnnotationTool =
  | 'pin'
  | 'rect'
  | 'circle'
  | 'arrow'
  | 'freehand'
  | 'timecode'
  | 'marker-in'
  | 'marker-out'
  | 'page-note'
  | 'text-highlight';

/**
 * Which side panel is expanded in the workspace shell.
 *
 * `identity` is only offered on an identity review — the tab is not
 * rendered otherwise, and the shell falls back to `details` if a stale persisted value names
 * it on a generic review.
 */
export type WorkspacePanel = 'details' | 'conversation' | 'checklist' | 'history' | 'identity';

/** Default drawing colour (semantic — resolved to a hex at the edge). */
export const DEFAULT_TOOL_COLOR = '#f43f5e';

interface WorkspaceState {
  /** Armed annotation tool, or `null` for pan/inspect. */
  activeTool: AnnotationTool | null;
  /** Current drawing colour (hex). */
  toolColor: string;
  /**
   * Last playback position emitted BY the viewer, in milliseconds (pointer arbitration:
   * `onTimeUpdate` flows one-way into the store; the store never drives the
   * viewer reactively — seeks go through `viewer.seekTo`).
   */
  playbackPositionMs: number;
  /** Active subject key — drives the toolbar's default `subjectKey`. */
  activeSegmentId: string | null;
  /** Which side panel is currently expanded. */
  activePanel: WorkspacePanel;
}

interface WorkspaceActions {
  setActiveTool: (tool: AnnotationTool | null) => void;
  setToolColor: (color: string) => void;
  /** Called from the viewer's `onTimeUpdate` — one-way ingest. */
  setPlaybackPositionMs: (ms: number) => void;
  setActiveSegmentId: (segmentId: string | null) => void;
  setActivePanel: (panel: WorkspacePanel) => void;
  /** Reset ephemeral state when leaving / switching reviews. */
  reset: () => void;
}

interface WorkspaceStore extends WorkspaceState {
  actions: WorkspaceActions;
}

const INITIAL_STATE: WorkspaceState = {
  activeTool: null,
  toolColor: DEFAULT_TOOL_COLOR,
  playbackPositionMs: 0,
  activeSegmentId: null,
  activePanel: 'details',
};

const useWorkspaceStoreInternal = create<WorkspaceStore>()((set) => ({
  ...INITIAL_STATE,
  actions: {
    setActiveTool: (activeTool) => set({ activeTool }),
    setToolColor: (toolColor) => set({ toolColor }),
    setPlaybackPositionMs: (playbackPositionMs) => set({ playbackPositionMs }),
    setActiveSegmentId: (activeSegmentId) => set({ activeSegmentId }),
    setActivePanel: (activePanel) => set({ activePanel }),
    reset: () => set({ ...INITIAL_STATE }),
  },
}));

/** The armed annotation tool (`null` = pan/inspect). */
export const useActiveTool = () => useWorkspaceStoreInternal((s) => s.activeTool);
/** The current drawing colour. */
export const useToolColor = () => useWorkspaceStoreInternal((s) => s.toolColor);
/** The last viewer-emitted playback position (ms). */
export const usePlaybackPositionMs = () => useWorkspaceStoreInternal((s) => s.playbackPositionMs);
/** The active segment id. */
export const useActiveSegmentId = () => useWorkspaceStoreInternal((s) => s.activeSegmentId);
/** The currently-expanded side panel. */
export const useActivePanel = () => useWorkspaceStoreInternal((s) => s.activePanel);

/** All workspace actions (single accessor — AGENTS.md rule 8). */
export const useWorkspaceActions = () => useWorkspaceStoreInternal((s) => s.actions);

/** Non-reactive snapshot accessor (for tests / imperative reads). */
export const workspaceStore = useWorkspaceStoreInternal;
