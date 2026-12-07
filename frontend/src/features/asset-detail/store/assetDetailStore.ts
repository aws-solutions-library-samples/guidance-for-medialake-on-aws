/**
 * Asset Detail Store
 *
 * Zustand store for managing asset detail page UI state.
 * Uses persist middleware for localStorage persistence.
 */

import { create } from 'zustand';
import { persist, subscribeWithSelector } from 'zustand/middleware';
import type { NavigationContext, ViewHistoryItem } from '../types';
import type { PlayerState } from '../types';
import type { Extent } from '@/shared/types/ref';
import {
  DEFAULT_LEFT_PANEL_TAB,
  DEFAULT_RIGHT_PANEL_TAB,
  normalizeLeftPanelTab,
  normalizeRightPanelTab,
  type LeftPanelTabId,
  type RightPanelTabId,
} from '../constants';
import {
  resolvePersistedLayoutPreset,
  resolvePreset,
  type AssetLayoutPreset,
  type PanelGeometry,
} from './layout-presets';

// Constants
const PANEL_MIN_WIDTH = 280;

/**
 * Upper bound on a panel's width, in px.
 *
 * Raised from 500 for the `metadata` layout preset, which gives the metadata
 * panel a third of the row: a third of a 1728px window is ~520px and a third of
 * a 2560px window is ~790px, so the old ceiling silently capped the preset on
 * any large display and the panel simply came out narrower than asked.
 *
 * This is a sanity ceiling rather than a layout rule — the preset's own
 * `MAX_PANEL_FRACTION` is what actually keeps the panel from crowding the
 * player, and it scales with the viewport instead of guessing at one.
 */
const PANEL_MAX_WIDTH = 1200;
const PANEL_DEFAULT_WIDTH = 320;
const MAX_HISTORY_ITEMS = 10;

/**
 * Clamp a value between min and max
 */
function clampWidth(width: number): number {
  return Math.max(PANEL_MIN_WIDTH, Math.min(PANEL_MAX_WIDTH, width));
}

/**
 * Default player state
 */
const defaultPlayerState: PlayerState = {
  playing: false,
  duration: 0,
  volume: 1,
  muted: false,
  playbackRate: 1,
  fullscreen: false,
  error: null,
  buffering: false,
  buffered: 0,
};

/**
 * A deep link's target inside the Files deck.
 *
 * Set from the URL (`?rep=&comp=&v=`) so a link can say "look at THIS
 * representation" rather than only "look at this asset". Held in the store rather
 * than threaded as props because the tab it has to open (`activeLeftTab`) already
 * lives here AND is persisted to localStorage — a deep link must be able to
 * override a tab the user last left on, which prop-threading cannot do.
 */
export interface AssetFocus {
  representationId: string;
  /** Highlight one component row within that representation. */
  componentId?: string;
  /** Open the history fan and inspect this version snapshot (a versionId). */
  version?: string;
}

/**
 * The marker a click selected — EPHEMERAL, client-only.
 *
 * Never persisted and never written back to the server. It is the handoff between
 * the two surfaces: the player owns the click, the Segment Metadata tab owns the
 * editor, and neither can pass the other a prop.
 *
 * `assetId` rides along on purpose. The clear paths (source switch, player
 * teardown) do run, but a selection that merely HAPPENS to be cleared in time is a
 * race; carrying the asset makes staleness structural, so a reader compares and
 * ignores rather than trusting that a cleanup fired first. `segmentId` from one
 * asset is meaningless on another, and an editor opened on it would be pointed at
 * a row that does not exist.
 */
export interface MarkerSelection {
  assetId: string;
  /**
   * The bar the marker sits on. OPAQUE — resolve it by matching `MarkerBar.id`,
   * never by parsing it. Namespace, alias, editability and the base version all
   * come off that bar, so they cannot drift from what the projection said.
   */
  barId: string;
  /**
   * The segment row's id — the identity an edit must CARRY on the way back so the
   * write's diff reports `changed` rather than `added` + `removed`.
   */
  segmentId: string;
  /** Where selection originated; panel actions preserve scroll while external picks reveal it. */
  origin: 'panel' | 'timeline' | 'player';
  /** Where it sits, for scroll-into-view and the editor's header. */
  startMs: number;
}

/** The deep-linked asset segment, as the route parsed it. Milliseconds, half-open. */
export interface SegmentFocus {
  assetId: string;
  /**
   * The extent exactly as the link named it, when the focus came from one. A subject made
   * from the focus (a comment on it) uses THIS, so it keys identically to the linked
   * segment — the millisecond fields below are for display and overlap only.
   */
  extent?: Extent;
  /** Canonical key of the asset segment (`refKey`), for dedupe and React keys. */
  refKey: string;
  kind: 'time_range' | 'time_point' | 'page_range' | 'region';
  startMs?: number;
  /** Absent for a time point / region frame. */
  endMs?: number;
  pageStart?: number;
  pageEnd?: number;
}

/**
 * A specific representation file the reader chose to load into the player.
 *
 * The player normally resolves the asset's `viewing_proxy` — one representation, chosen by
 * purpose. That answers "show me this asset" and cannot answer "let me hear the vocals
 * stem", because the stems are separate representations that no purpose-based resolve will
 * pick while a viewing proxy exists. Worse, purpose alone is not even unique: this asset has
 * sixteen `stem_vocals` representations, so a request to play "the vocals" names a set. The
 * selection therefore carries the exact representation, component and URI the reader
 * clicked, not a purpose to re-resolve.
 *
 * EPHEMERAL and client-only, like {@link MarkerSelection}, and carrying `assetId` for the
 * same reason: navigating to another asset must not leave the player pointed at bytes that
 * belong to the previous one. A reader compares rather than trusting that a cleanup ran.
 *
 * `format` decides which viewer renders it. It cannot be inferred from the asset: a stem is
 * a WAV on an MP4 asset, so following the asset type would hand a video player an audio file.
 */
export interface PlaybackSelection {
  assetId: string;
  representationId: string;
  componentId: string;
  /** The managed `s3://` location. Signed on demand; never played directly. */
  uri: string;
  /** Component format (e.g. "wav"), lower-cased. Picks the viewer. */
  format: string;
  /** What to call it in the player chrome and the ▶ pill, already humanised. */
  label: string;
  /**
   * An older version of the representation. Played by
   * resolving that exact version rather than signing `uri`; absent for current.
   */
  versionId?: string;
  /** The purpose to resolve that version under (the representation's purpose). */
  purpose?: string;
}

/**
 * Asset detail store state
 */
interface AssetDetailState {
  // Panel state
  leftPanelOpen: boolean;
  leftPanelWidth: number;
  rightPanelOpen: boolean;
  rightPanelWidth: number;
  activeLeftTab: LeftPanelTabId;
  activeRightTab: RightPanelTabId;

  /**
   * The named column geometry in effect — see `layout-presets.ts`.
   *
   * Stored rather than derived because the `metadata` preset is a FRACTION of the
   * row: its px width changes with the window, so the intent ("a third") has to
   * outlive any particular measurement. Toggling or dragging a panel drops this
   * to `custom`, so the switcher never claims a preset the geometry has left.
   */
  layoutPreset: AssetLayoutPreset;

  // Marker bars / Segment Metadata: hidden VISIBILITY KEYS — 👁 toggles
  // membership. A key is `namespace`, or `namespace:level` for a lane split out
  // of a levels block; the server sends the same string as a bar's
  // `visibilityKey`, so the tab and the player toggle one set.
  // Default = every lane visible, so state tracks the exceptions.
  hiddenLanes: string[];

  // Namespaces the user has opted into seeing CANDIDATE content for.
  //
  // Candidate is opt-in, not a fallback. A candidate-only lane used to render
  // identically to an approved one (`production ?? candidate`), which in QC
  // reads as "this is signed off" when nothing is. Default = production only,
  // so state tracks the opt-ins.
  //
  // Alias-free `hiddenLanes` plus this list are the two axes of lane
  // visibility, and BOTH are shared by the tab and the player — a per-surface
  // opt-in would let the two show different data for the same lane.
  candidateLanes: string[];

  // The marker a click selected, or null. Ephemeral — see `MarkerSelection`.
  selectedMarker: MarkerSelection | null;

  /**
   * A lane a deep link asked to show (`?lane=`), by namespace.
   *
   * Ephemeral and separate from `hiddenLanes`: the link requests a look at this lane now,
   * it does not edit the 👁 preference. `useMarkerBars` mounts the hinted production bar
   * over the budget and over a hidden state; the Segment Metadata tab opens on it.
   */
  laneHint: string | null;

  /**
   * The asset segment a deep link named (`?seg=`), parsed.
   *
   * Identity only (an extent on the asset); the seek point rides `?at=`/`?t=` separately
   * because a merged search moment opens at its best match, not at the extent's start.
   * The tab selects the rows in the hinted lane that overlap it.
   */
  segmentFocus: SegmentFocus | null;

  // Deep-link target inside the Files deck, or null when arriving normally.
  focus: AssetFocus | null;

  /**
   * The representation file the reader loaded from the Files panel, or null to play the
   * asset's own viewing proxy. See {@link PlaybackSelection}.
   */
  playbackSelection: PlaybackSelection | null;

  /**
   * The asset whose player has reported ready (or given up waiting for it), or null.
   *
   * Background reads that nothing on screen waits for (the initial relation and lane
   * preload) start only once this names the asset, so they do not compete with the
   * player's start-up requests. Not persisted; a different asset never matches.
   */
  playerSettledAssetId: string | null;

  // Player state
  playerState: PlayerState;

  // Navigation
  viewHistory: ViewHistoryItem[];
  navigationContext: NavigationContext | null;
}

/**
 * Asset detail store actions
 */
interface AssetDetailActions {
  // Panel actions
  toggleLeftPanel: () => void;
  toggleRightPanel: () => void;
  setLeftPanelOpen: (open: boolean) => void;
  setRightPanelOpen: (open: boolean) => void;
  setLeftPanelWidth: (width: number) => void;
  setRightPanelWidth: (width: number) => void;
  setActiveLeftTab: (tab: LeftPanelTabId) => void;
  setActiveRightTab: (tab: RightPanelTabId) => void;

  /**
   * Switch to a named layout preset.
   *
   * `rowWidth` is the measured width of the layout row, needed because the
   * `metadata` preset is a fraction of it. Pass 0 when unmeasured and the preset
   * is recorded without touching widths, so the geometry effect can settle it on
   * the next measurement rather than writing a guess.
   */
  applyLayoutPreset: (preset: AssetLayoutPreset, rowWidth: number) => void;

  /**
   * Re-resolve the ACTIVE preset against a new row width.
   *
   * Called on resize so "a third" stays a third. A no-op unless the active preset
   * is fraction-based, so it cannot disturb a width the user chose by hand.
   */
  reflowLayoutPreset: (rowWidth: number) => void;

  // Lane actions
  toggleLane: (laneKey: string) => void;
  /**
   * Hide or show many lanes at once — a group's, or every lane on the asset. Other
   * keys (levels, lanes outside the set) keep their state.
   */
  setLanesHidden: (laneKeys: string[], hidden: boolean) => void;
  /** Opt a namespace in/out of showing its candidate content. */
  toggleCandidateLane: (namespace: string) => void;

  /** Set a panel-origin selection without toggling it away on repeat activation. */
  setMarkerSelection: (selection: MarkerSelection) => void;
  /** Toggle an external marker so a second canvas/timeline click closes its editor. */
  toggleMarkerSelection: (selection: MarkerSelection) => void;
  /** Drop the selection. Called on source switch, teardown and editor close. */
  clearMarkerSelection: () => void;

  // Deep-link focus
  setFocus: (focus: AssetFocus | null) => void;
  /** Set or clear the `?lane=` hint and the `?seg=` segment the route parsed. */
  setDeepLinkSegment: (segment: SegmentFocus | null, laneHint: string | null) => void;

  /**
   * Load one representation file into the player, or pass null to fall back to the asset's
   * own viewing proxy. See {@link PlaybackSelection}.
   */
  selectPlaybackFile: (selection: PlaybackSelection | null) => void;

  // Player start-up
  markPlayerSettled: (assetId: string) => void;

  // Player actions
  updatePlayerState: (state: Partial<PlayerState>) => void;
  resetPlayerState: () => void;

  // Navigation actions
  addToHistory: (item: Omit<ViewHistoryItem, 'viewedAt'>) => void;
  clearHistory: () => void;
  setNavigationContext: (context: NavigationContext | null) => void;
  navigateToPrevious: () => string | null;
  navigateToNext: () => string | null;
}

/**
 * Internal store - not exported directly
 */
const useAssetDetailStore = create<AssetDetailState & { actions: AssetDetailActions }>()(
  subscribeWithSelector(
    persist(
      (set, get) => ({
        // Initial state
        leftPanelOpen: true,
        leftPanelWidth: PANEL_DEFAULT_WIDTH,
        rightPanelOpen: true,
        rightPanelWidth: PANEL_DEFAULT_WIDTH,
        activeLeftTab: DEFAULT_LEFT_PANEL_TAB,
        activeRightTab: DEFAULT_RIGHT_PANEL_TAB,
        layoutPreset: 'balanced' as AssetLayoutPreset,
        hiddenLanes: [],
        candidateLanes: [],
        laneHint: null,
        segmentFocus: null,
        selectedMarker: null,
        focus: null,
        playbackSelection: null,
        playerSettledAssetId: null,
        playerState: defaultPlayerState,
        viewHistory: [],
        navigationContext: null,

        // Actions namespace
        actions: {
          // Panel actions. Every one of these drops the layout to `custom`:
          // the user has just contradicted the preset, and a switcher still
          // highlighting it would be lying about what is on screen.
          toggleLeftPanel: () =>
            set((state) => ({ leftPanelOpen: !state.leftPanelOpen, layoutPreset: 'custom' })),

          toggleRightPanel: () =>
            set((state) => ({ rightPanelOpen: !state.rightPanelOpen, layoutPreset: 'custom' })),

          setLeftPanelOpen: (open) => set({ leftPanelOpen: open, layoutPreset: 'custom' }),

          setRightPanelOpen: (open) => set({ rightPanelOpen: open, layoutPreset: 'custom' }),

          setLeftPanelWidth: (width) =>
            set({ leftPanelWidth: clampWidth(width), layoutPreset: 'custom' }),

          setRightPanelWidth: (width) =>
            set({ rightPanelWidth: clampWidth(width), layoutPreset: 'custom' }),

          setActiveLeftTab: (tab) => set({ activeLeftTab: tab }),

          setActiveRightTab: (tab) => set({ activeRightTab: tab }),

          applyLayoutPreset: (preset, rowWidth) => {
            const resolved = resolvePreset(preset, {
              rowWidth,
              minWidth: PANEL_MIN_WIDTH,
              maxWidth: PANEL_MAX_WIDTH,
              defaultWidth: PANEL_DEFAULT_WIDTH,
            });
            // Record the intent even when it cannot be resolved yet (row not
            // measured): `reflowLayoutPreset` settles the widths once it is.
            set(resolved ? { ...resolved, layoutPreset: preset } : { layoutPreset: preset });
          },

          reflowLayoutPreset: (rowWidth) => {
            const { layoutPreset } = get();
            if (layoutPreset !== 'metadata') return; // the only fraction-based preset
            const resolved = resolvePreset(layoutPreset, {
              rowWidth,
              minWidth: PANEL_MIN_WIDTH,
              maxWidth: PANEL_MAX_WIDTH,
              defaultWidth: PANEL_DEFAULT_WIDTH,
            });
            if (!resolved) return;
            const current = get();
            // Guard the write so a resize that changes nothing does not churn
            // the store (and, through persist, localStorage) on every frame.
            if (
              current.rightPanelWidth === resolved.rightPanelWidth &&
              current.leftPanelOpen === resolved.leftPanelOpen &&
              current.rightPanelOpen === resolved.rightPanelOpen
            ) {
              return;
            }
            set({ ...resolved, layoutPreset });
          },

          // Deep-link focus. Setting a focus also forces the Files tab: the
          // target only exists there, and `activeLeftTab` is persisted, so a
          // recipient whose last visit ended on Pipelines would otherwise follow
          // the link and see nothing.
          setFocus: (focus) => set(focus ? { focus, activeLeftTab: 'files' } : { focus: null }),
          setDeepLinkSegment: (segment, laneHint) => set({ segmentFocus: segment, laneHint }),

          // Loading a file also drops any marker selection: the markers on screen belong to
          // the previous source's timeline, and a segment editor left open over them would
          // be pointed at offsets in different audio.
          selectPlaybackFile: (selection) =>
            set({ playbackSelection: selection, selectedMarker: null }),

          markPlayerSettled: (assetId) => {
            if (get().playerSettledAssetId !== assetId) set({ playerSettledAssetId: assetId });
          },

          // Lane actions (👁 wiring — eyes never collapse)
          toggleLane: (laneKey) =>
            set((state) => ({
              hiddenLanes: state.hiddenLanes.includes(laneKey)
                ? state.hiddenLanes.filter((k) => k !== laneKey)
                : [...state.hiddenLanes, laneKey],
            })),

          setLanesHidden: (laneKeys, hidden) =>
            set((state) => {
              const keys = new Set(laneKeys);
              const kept = state.hiddenLanes.filter((k) => !keys.has(k));
              return { hiddenLanes: hidden ? [...kept, ...keys] : kept };
            }),

          // Candidate opt-in. Keyed on the NAMESPACE, not a visibility key: a
          // lane's split bars share one alias, so opting in per level would let
          // one level show approved content while another showed a draft.
          toggleCandidateLane: (namespace) =>
            set((state) => ({
              candidateLanes: state.candidateLanes.includes(namespace)
                ? state.candidateLanes.filter((n) => n !== namespace)
                : [...state.candidateLanes, namespace],
            })),

          // Panel rows SET selection so repeat activation can re-seek without closing
          // the editor. Timeline/player markers TOGGLE because the same external
          // affordance is also their close gesture.
          setMarkerSelection: (selection) => set({ selectedMarker: selection }),

          toggleMarkerSelection: (selection) =>
            set((state) => {
              const current = state.selectedMarker;
              const same =
                current != null &&
                current.assetId === selection.assetId &&
                current.barId === selection.barId &&
                current.segmentId === selection.segmentId;
              return { selectedMarker: same ? null : selection };
            }),

          clearMarkerSelection: () =>
            // Guarded so a teardown on a page with no selection does not publish
            // a new state object and re-render every subscriber.
            set((state) => (state.selectedMarker === null ? {} : { selectedMarker: null })),

          // Player actions
          updatePlayerState: (newState) =>
            set((state) => ({
              playerState: { ...state.playerState, ...newState },
            })),

          resetPlayerState: () => set({ playerState: defaultPlayerState }),

          // Navigation actions
          addToHistory: (item) =>
            set((state) => {
              const newItem: ViewHistoryItem = {
                ...item,
                viewedAt: new Date().toISOString(),
              };

              // Remove existing entry for same asset
              const filtered = state.viewHistory.filter((h) => h.assetId !== item.assetId);

              // Add new item at the beginning and limit to max items
              const newHistory = [newItem, ...filtered].slice(0, MAX_HISTORY_ITEMS);

              return { viewHistory: newHistory };
            }),

          clearHistory: () => set({ viewHistory: [] }),

          setNavigationContext: (context) => set({ navigationContext: context }),

          navigateToPrevious: () => {
            const { navigationContext } = get();
            if (!navigationContext?.assetIds || navigationContext.currentIndex === undefined) {
              return null;
            }

            const prevIndex = navigationContext.currentIndex - 1;
            if (prevIndex < 0) {
              return null;
            }

            return navigationContext.assetIds[prevIndex] || null;
          },

          navigateToNext: () => {
            const { navigationContext } = get();
            if (!navigationContext?.assetIds || navigationContext.currentIndex === undefined) {
              return null;
            }

            const nextIndex = navigationContext.currentIndex + 1;
            if (nextIndex >= navigationContext.assetIds.length) {
              return null;
            }

            return navigationContext.assetIds[nextIndex] || null;
          },
        },
      }),
      {
        name: 'asset-detail-storage',
        // Only persist panel state, not player state or navigation.
        // `focus` is deliberately absent: it is a deep link's target for ONE
        // visit. Persisting it would re-highlight a representation on every
        // later visit, long after the link that asked for it is forgotten.
        // `selectedMarker` is absent for the same class of reason and a harder
        // one: it names a segment row on a specific asset, so a persisted value
        // would open an editor on a row from a previous session.
        partialize: (state) => ({
          leftPanelOpen: state.leftPanelOpen,
          leftPanelWidth: state.leftPanelWidth,
          rightPanelOpen: state.rightPanelOpen,
          rightPanelWidth: state.rightPanelWidth,
          activeLeftTab: state.activeLeftTab,
          activeRightTab: state.activeRightTab,
          layoutPreset: state.layoutPreset,
          viewHistory: state.viewHistory,
        }),
        // Shallow-merge persisted state over defaults (preserving `actions`),
        // and normalize possibly-stale persisted tab ids onto the locked-axis IA.
        merge: (persisted, current) => {
          const persistedState = (persisted ?? {}) as Partial<AssetDetailState>;
          return {
            ...current,
            ...persistedState,
            activeLeftTab: normalizeLeftPanelTab(persistedState.activeLeftTab),
            activeRightTab: normalizeRightPanelTab(persistedState.activeRightTab),
            // Same reason as the tabs: a persisted preset from an older build (or
            // a hand-edited localStorage) must not put an unknown string into the
            // union the switcher renders from. A record with widths but no preset
            // reads as `custom` rather than claiming one — see the helper.
            layoutPreset: resolvePersistedLayoutPreset(persisted, current.layoutPreset),
          } as typeof current;
        },
      }
    )
  )
);

// PUBLIC API - Atomic Selectors (Exported Custom Hooks)

// Panel state selectors
export const useLeftPanelOpen = () => useAssetDetailStore((state) => state.leftPanelOpen);
export const useRightPanelOpen = () => useAssetDetailStore((state) => state.rightPanelOpen);
export const useLeftPanelWidth = () => useAssetDetailStore((state) => state.leftPanelWidth);
export const useRightPanelWidth = () => useAssetDetailStore((state) => state.rightPanelWidth);
export const useActiveLeftTab = () => useAssetDetailStore((state) => state.activeLeftTab);
export const useActiveRightTab = () => useAssetDetailStore((state) => state.activeRightTab);
export const useLayoutPreset = () => useAssetDetailStore((state) => state.layoutPreset);

// Lane visibility selector (👁 wiring)
export const useHiddenLanes = () => useAssetDetailStore((state) => state.hiddenLanes);

// Candidate opt-in selector. Shared with the marker bars so the tab and the
// player cannot show different aliases for the same lane.
export const useCandidateLanes = () => useAssetDetailStore((state) => state.candidateLanes);

/** The `?lane=` hint, shared by the marker bars and the Segment Metadata tab. */
export const useLaneHint = () => useAssetDetailStore((state) => state.laneHint);

/** The `?seg=` asset segment the route parsed, or null. */
export const useSegmentFocus = () => useAssetDetailStore((state) => state.segmentFocus);

/**
 * The selected marker, scoped to the asset asking for it.
 *
 * Takes the assetId and returns null on a mismatch rather than exposing the raw
 * value: a selection from a previous asset is not "a selection I should ignore
 * later", it is not a selection at all, and every reader making that comparison
 * for itself is how one of them forgets.
 */
export const useSelectedMarker = (assetId: string | undefined): MarkerSelection | null =>
  useAssetDetailStore((state) =>
    state.selectedMarker && state.selectedMarker.assetId === assetId ? state.selectedMarker : null
  );

// Deep-link focus selector
export const useAssetFocus = () => useAssetDetailStore((state) => state.focus);

/**
 * The representation file loaded into the player, scoped to one asset.
 *
 * Returns null when the selection belongs to a different asset, so navigating away falls
 * back to that asset's own viewing proxy rather than playing the previous asset's bytes.
 */
export const usePlaybackSelection = (assetId: string | undefined): PlaybackSelection | null =>
  useAssetDetailStore((state) =>
    state.playbackSelection && state.playbackSelection.assetId === assetId
      ? state.playbackSelection
      : null
  );

/** Whether this asset's player has reported ready, or the wait for it has ended. */
export const usePlayerSettled = (assetId: string | undefined): boolean =>
  useAssetDetailStore((state) => assetId !== undefined && state.playerSettledAssetId === assetId);

/**
 * The representation currently in focus, read OUTSIDE React.
 *
 * For the chat context builder, which derives its payload in a plain helper
 * rather than a hook (same shape as `getSelectedProfileId`). The agent needs it
 * because an edit request ("remove the background") applies to the
 * representation the user is LOOKING at; without it the runtime falls back to
 * `source_original`, which on many assets is a placeholder stub rather than the
 * full-size image.
 *
 * Returns `null` when arriving without a deep link — the caller then omits the
 * key rather than asserting a representation the user never chose.
 */
export const getFocusedRepresentationId = (): string | null =>
  useAssetDetailStore.getState().focus?.representationId ?? null;

// Player state selector
export const usePlayerState = () => useAssetDetailStore((state) => state.playerState);

// Navigation selectors
export const useViewHistory = () => useAssetDetailStore((state) => state.viewHistory);
export const useNavigationContext = () => useAssetDetailStore((state) => state.navigationContext);

// Actions selector - single stable reference for all actions
export const useAssetDetailActions = () => useAssetDetailStore((state) => state.actions);

// Export constants for use in components
export { PANEL_MIN_WIDTH, PANEL_MAX_WIDTH, PANEL_DEFAULT_WIDTH };
export type { AssetLayoutPreset, PanelGeometry };
