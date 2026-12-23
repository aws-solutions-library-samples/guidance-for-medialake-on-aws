/**
 * Drives the player's marker bars from the server's lane projection.
 *
 * The thin React layer over three pure pieces and one stateful one: the bars query,
 * `selectMarkerBars` (which bars, what colour), `projectSegmentsToMarkers`
 * (rows → markers) and `MarkerBarRegistry` (the only thing that touches Omakase).
 * Everything hard lives in those; this decides *when*.
 *
 * WHY THE REGISTRY IS IN A REF AND THE RELEASE FN IS STABLE
 * There is a chicken-and-egg between this hook and `useOmakasePlayer`: teardown has
 * to run before the player releases its media, so the player needs a callback from
 * here — but the host this hook drives comes FROM the player. It resolves because
 * `release` is stable and reads the registry through a ref, so it can be handed to
 * the player before a registry (or a host) exists.
 *
 * MARKERS ARE FETCHED FOR MOUNTED BARS ONLY
 * A lane can hold thousands of rows. Fetching every lane to paint ten bars would
 * mean reading data for lanes the user cannot see, so each mounted bar gets its own
 * paginated query and nothing else is read.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useRouter } from '@tanstack/react-router';
import { mapOptions, usePathMap } from '@/shared/components/navigation/spaceLinks';
import { logger } from '@/utils/logger';
import { MarkerBarRegistry, type MarkerBarHost } from '@/shared/player/MarkerBarRegistry';
import { readMarkerPayload } from '@/shared/player/markerBarProjection';
import { selectMarkerBars, type MarkerBarSelection } from '@/shared/player/markerBarSelection';
import { useI18n } from '@/i18n';
import { useMarkerPalette } from '@/shared/player/useMarkerPalette';
import type { SearchMatchSpan } from '@/shared/player/searchMatchBar';
import { useLinkedRangeBar } from '@/shared/player/useLinkedRangeBar';
import { useMarkerBars as useMarkerBarsQuery, type MarkerBar } from '../api/segments';
import {
  useAssetDetailActions,
  useCandidateLanes,
  useHiddenLanes,
  useLaneHint,
  useSelectedMarker,
} from '../store/assetDetailStore';
import { useSegmentEditorGuard } from '../context/SegmentEditorGuardContext';

export interface UseMarkerBarsOptions {
  assetId: string | undefined;
  /** From `useOmakasePlayer`; null until a player exists. */
  host: MarkerBarHost | null;
  /** Seek in seconds. Wired to the player's controls. */
  onSeek?: (seconds: number) => void;
  /** True once main media AND the timeline are ready to take markers. */
  enabled?: boolean;
  /**
   * The span a search result said matched, from the route's `?t=`/`?te=`.
   *
   * Drives one extra bar that is NOT a server lane — see `searchMatchBar`. Absent on every
   * other route into the asset, and the registry prunes the bar when it goes away.
   */
  matchSpan?: SearchMatchSpan | null;
  /**
   * Label for that bar and its marker. Defaults to "Interview" for a span that carried
   * parts (an interview link) and "Search match" otherwise.
   */
  matchLabel?: string;
  /**
   * The port over the theme's own scrubber (`useOmakasePlayer`'s `progressBarHost`). The
   * match bar is drawn there, inside Omakase's timeline, never over the picture.
   */
  progressHost?: MarkerBarHost | null;
  /**
   * Seconds added to the span to place it in player time. 0 for a file; a live-source
   * hour's TAMS load begins at its first segment, not at the hour's start.
   */
  rangeOffsetSeconds?: number;
  /**
   * `useOmakasePlayer`'s `mediaLoadId`. A new value rebuilds the range bar, because
   * Omakase clears the scrubber's markers on every load, an in-place reload included.
   */
  mediaLoadId?: number;
  /** Read the server's lanes. Off for a player that shows none (embedded, live). */
  lanes?: boolean;
  /**
   * Draw the lanes as overlay bars on the player's own chroming. Off when the host
   * renders the lanes elsewhere (the labelled timeline below the video): the overlay
   * then carries only the search-match bar, which marks where the player is.
   */
  overlayLanes?: boolean;
}

export interface UseMarkerBarsResult {
  /** Every bar the server returned, unfiltered — for the tab and for counts. */
  bars: MarkerBar[];
  /** What was mounted, deferred by the budget, or hidden by the user. */
  selection: MarkerBarSelection;
  /** The live registry, for the per-bar marker feeds. Null before a player exists. */
  registry: MarkerBarRegistry | null;
  /**
   * Tear down every bar and track. Stable identity, safe before a registry
   * exists — hand this to `useOmakasePlayer`'s `onMediaWillRelease`.
   */
  release: () => void;
  isLoading: boolean;
}

export function useMarkerBars({
  assetId,
  host,
  onSeek,
  enabled = true,
  matchSpan = null,
  matchLabel,
  overlayLanes = true,
  progressHost = null,
  rangeOffsetSeconds = 0,
  mediaLoadId = 0,
  lanes = true,
}: UseMarkerBarsOptions): UseMarkerBarsResult {
  const { t } = useI18n(['assets']);
  // Translated fallback, never an English literal. `matchLabel` is rendered as the search
  // match bar's name, so a caller that omitted it used to ship 'Search match' into every
  // locale — and `i18next/no-literal-string` runs with `markupOnly: true`, so a default
  // parameter value is invisible to it and lint could never catch the leak. Reuses the key
  // the player already passes, so no new locale entries are introduced.
  const resolvedMatchLabel =
    matchLabel ??
    (matchSpan?.kind === 'interview'
      ? t('PLAYER.INTERVIEW_RANGE')
      : matchSpan?.kind === 'story'
        ? t('PLAYER.STORY_RANGE')
        : t('PLAYER.SEARCH_MATCH'));
  const guestLabel = t('PLAYER.GUEST_JOINS');
  // Without a router (a unit-test harness) a story band click only seeks. `warn: false`
  // because the hook is legitimately rendered outside one there.
  const router = useRouter({ warn: false });
  const pathMap = usePathMap();
  const pathMapRef = useRef(pathMap);
  const routerRef = useRef(router);
  useEffect(() => {
    routerRef.current = router;
    pathMapRef.current = pathMap;
  }, [router, pathMap]);
  const palette = useMarkerPalette();
  const hiddenLanes = useHiddenLanes();
  const candidateLanes = useCandidateLanes();
  const laneHint = useLaneHint();
  const { toggleMarkerSelection, clearMarkerSelection } = useAssetDetailActions();
  const { requestTransition } = useSegmentEditorGuard();
  const selectedMarker = useSelectedMarker(assetId);
  const { data: bars = [], isLoading } = useMarkerBarsQuery(lanes ? assetId : undefined);

  // Declared before the effect that sets it: React Compiler rejects reading a
  // binding before its declaration, and the effect below calls `setRegistry`.
  //
  // Both a ref and state on purpose. The ref backs the STABLE `release` handed to
  // the player (which must not change identity per source); the state is what makes
  // the marker feeds re-render when a registry appears.
  const [registry, setRegistry] = useState<MarkerBarRegistry | null>(null);
  const registryRef = useRef<MarkerBarRegistry | null>(null);
  const onSeekRef = useRef(onSeek);
  // The click handler is installed once per PLAYER but has to name the CURRENT
  // asset when it selects, and the asset changes under it on a source switch.
  const assetIdRef = useRef(assetId);
  useEffect(() => {
    // Synced in an effect, never during render: React Compiler forbids a
    // render-phase ref mutation.
    onSeekRef.current = onSeek;
  }, [onSeek]);
  useEffect(() => {
    assetIdRef.current = assetId;
  }, [assetId]);

  /**
   * Stable teardown. Handed to the player, which calls it before releasing media
   * and before destroying — so it must not depend on anything that changes per
   * source, and must be safe when there is nothing to tear down yet.
   *
   * Also drops the marker selection ("clear selection/focus"):
   * the selection names a segment row on the asset being released, and leaving it
   * behind would point the editor at a row the new source does not have.
   * `clearMarkerSelection` comes off the store's stable `actions` object, so
   * naming it here does not cost this callback its identity.
   */
  const release = useCallback(() => {
    registryRef.current?.dispose();
    registryRef.current = null;
    clearMarkerSelection();
  }, [clearMarkerSelection]);

  const selection = useMemo(
    () => selectMarkerBars(bars, { palette, hiddenLanes, candidateLanes, laneHint }),
    [bars, palette, hiddenLanes, candidateLanes, laneHint]
  );

  // One registry per host. Keyed on the host, which is stable for a player's
  // lifetime, so this runs once per PLAYER rather than once per source.
  // (`toggleMarkerSelection` is named as a dependency for correctness but comes
  // off the store's stable `actions` object, so it does not add a re-run.)
  useEffect(() => {
    if (!host) return;
    const registry = new MarkerBarRegistry({
      host,
      onMarkerClick: (data) => {
        const payload = readMarkerPayload(data);
        if (!payload) return;
        // A story band opens the story's page; its parts keep the seek-and-select below.
        if (payload.linkEntityId && routerRef.current) {
          void routerRef.current.navigate(
            mapOptions(pathMapRef.current, {
              to: '/metadata/entities/$entityId',
              params: { entityId: payload.linkEntityId },
            })
          );
          return;
        }
        // Selection and seek are one guarded transition while an edit is dirty.
        // Ephemeral selection. The click is the ONLY way into the
        // per-marker editor, so it both moves the playhead and names the row.
        // Still never a write.
        const currentAssetId = assetIdRef.current;
        if (currentAssetId) {
          void requestTransition(() => {
            onSeekRef.current?.(payload.startMs / 1000);
            toggleMarkerSelection({
              assetId: currentAssetId,
              barId: payload.barId,
              segmentId: payload.segmentId,
              startMs: payload.startMs,
              origin: 'player',
            });
          });
        } else {
          onSeekRef.current?.(payload.startMs / 1000);
        }
      },
      onError: (message, error) =>
        logger.warn(`[useMarkerBars] ${message}`, {
          error: error instanceof Error ? error.message : String(error),
        }),
    });
    registryRef.current = registry;
    setRegistry(registry);
    return () => {
      registry.dispose();
      if (registryRef.current === registry) registryRef.current = null;
      setRegistry((current) => (current === registry ? null : current));
      // Same pairing as `release`, for the same reason — the selection names a
      // marker on THIS registry's bars, so it must not outlive them. Unmounting
      // used to leave it in the store, and because `useSelectedMarker` only
      // filters by asset id, remounting the same asset's player resurrected a
      // selection pointing at a row that may no longer exist. Doing it here
      // rather than trusting every caller to call `release` first is what makes
      // the invariant belong to the hook that owns the selection.
      clearMarkerSelection();
    };
  }, [host, toggleMarkerSelection, clearMarkerSelection, requestTransition]);

  // Reconcile the mounted bars. `void` because sync is async (bar creation is) and
  // an effect cannot be: the registry's epoch is what makes a late resolution safe,
  // so there is nothing here to await.
  // The overlay carries only the server's lanes, and only when asked to. The linked
  // range (search match or interview) is on the scrubber's own bar below.
  const specs = useMemo(
    () => (overlayLanes ? selection.specs : []),
    [overlayLanes, selection.specs]
  );

  useEffect(() => {
    const registry = registryRef.current;
    if (!registry || !enabled) return;
    void registry.sync(specs);
  }, [specs, enabled]);

  // The linked range, on the theme's scrubber (`PROGRESS_BAR`): Omakase's own timeline,
  // so nothing sits over the picture or the controls. Shared with the card players; see
  // `useLinkedRangeBar` for why it is rebuilt per media load.
  const seekViaRef = useCallback((seconds: number) => onSeekRef.current?.(seconds), []);
  useLinkedRangeBar({
    progressHost,
    span: matchSpan,
    label: resolvedMatchLabel,
    offsetSeconds: rangeOffsetSeconds,
    enabled,
    mediaLoadId,
    onSeek: seekViaRef,
    guestLabel,
  });

  // Push the reader's selection onto the canvas.
  //
  // Declared AFTER the sync effect deliberately: effects run in declaration
  // order, so on an update that both mounts bars and changes the selection, the
  // bars exist by the time this runs. Ordering is belt-and-braces rather than
  // load-bearing — the registry holds the selection durably and re-resolves it
  // whenever a lane's markers land, precisely so a selection can arrive before
  // the lane it names.
  //
  // Depends on `registry` (the state, not the ref) so it also runs the moment a
  // registry first appears; `setSelection` is idempotent, so the extra run is free.
  useEffect(() => {
    const current = registryRef.current;
    if (!current) return;
    current.setSelection(
      selectedMarker ? { barId: selectedMarker.barId, segmentId: selectedMarker.segmentId } : null
    );
  }, [selectedMarker, registry]);

  return { bars, selection, release, isLoading, registry };
}
