/**
 * Asset Detail Route
 *
 * Route component for viewing individual asset details.
 * Uses validated search params via Zod and route loader for data prefetching.
 *
 * @requirements 1.1
 */

import { useLocation, useRouterState } from '@tanstack/react-router';
import type { PageNavigate } from '@/shared/components/navigation/pageNavigate';
import { useNavigate } from '@/shared/components/navigation/spaceLinks';
import { useNavigateBack } from '@/shared/components/navigation';
import { useCallback, useEffect, useMemo } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { parseRangeParts } from '@/shared/player/searchMatchBar';
import {
  extentSeekSeconds,
  parseExtentParam,
  parseRef,
  rationalToMicroseconds,
  refKey,
} from '@/shared/types/ref';
import { extentWindowMs } from '@/features/asset-bin/utils/toBinItem';
import { AssetDetailPage, AssetDetailError, useAssetDetailActions } from '@/features/asset-detail';
// Loader-time imports come from their own modules, NOT the feature barrel: the
// router splits the component out of this file, but anything the `loader`
// references stays in the eager route module, and importing a value through
// the barrel kept the whole asset-detail UI (and, through it, the entities
// barrel and MapLibre, ~1 MB) in the entry chunk of every page.
import { assetDetailKeys } from '@/features/asset-detail/api/keys';
import { type LeftPanelTabId, type RightPanelTabId } from '@/features/asset-detail/constants';
import type { Asset } from '@/features/asset-detail/types';
import { useRecordAssetTouch } from '@/features/me/api/meHooks';
import { getLastSearchHref } from '@/features/search/lastSearchHref';

interface AssetDetailHistoryState {
  assetDetailTabsConsumed?: boolean;
}

/** The `/assets/$assetId` URL state: the route's `validateSearch` output. */
export interface AssetDetailSearch {
  source?: 'search' | 'collection' | 'workflow' | 'direct';
  sourceId?: string;
  sourceName?: string;
  assetIds?: string[];
  currentIndex?: number;
  leftTab?: LeftPanelTabId;
  rightTab?: RightPanelTabId;
  rep?: string;
  comp?: string;
  v?: string;
  t?: number;
  te?: number;
  ts?: number;
  gj?: number;
  parts?: string;
  seg?: string;
  lane?: string;
}

export interface AssetDetailRoutePageProps {
  assetId: string;
  /** The route's validated search. */
  search: AssetDetailSearch;
  /** Rewrites this page's own address (Console's route file or Library passes it). */
  navigate: PageNavigate<AssetDetailSearch>;
  /** The id of the route this page is mounted under, to tell when it is being left. */
  routeId: string;
  /**
   * Whether a pending match is this asset's page. Console's own: the route id and its
   * `assetId` param. A host that mounts the page under another route (Library's splat) gives
   * its own.
   */
  isThisPage?: (match: { routeId: string; params: Record<string, unknown> }) => boolean;
}

export function AssetDetailRouteError({ error, reset }: { error: Error; reset: () => void }) {
  const navigate = useNavigate();
  return (
    <AssetDetailError error={error} onRetry={reset} onBack={() => navigate({ to: '/assets' })} />
  );
}

export function AssetDetailRoutePage({
  assetId,
  search,
  navigate,
  routeId,
  isThisPage = (match) => match.routeId === routeId && match.params.assetId === assetId,
}: AssetDetailRoutePageProps) {
  const open = useNavigate();
  /**
   * Whether this page is being LEFT — a navigation to another page (or to another
   * asset) is in flight.
   *
   * The router moves `state.location` to the destination the moment a navigation
   * starts, while this component keeps rendering from `state.matches` until the
   * destination has loaded. Inside that window the location — and so everything
   * derived from it, like the consumed flag below — already describes the OTHER
   * page, and a `from`-relative `navigate` takes its `$assetId` from the
   * destination's params, which has none. The tab-search writer tripped exactly
   * that: the flag flipped, the sync effect re-fired, and its `replace` overwrote
   * whatever the user had just clicked into with `/assets/undefined?<destination
   * search>` (live report: every "view on canvas", sidebar link and Back from an
   * asset landed on "Asset unavailable"). `pendingMatches` is set in the same
   * store update as the new location and cleared when the destination commits,
   * so it is the exact extent of that window.
   */
  const leaving = useRouterState({
    select: (state) =>
      state.pendingMatches !== undefined &&
      !state.pendingMatches.some((match) =>
        isThisPage({ routeId: match.routeId, params: match.params as Record<string, unknown> })
      ),
  });
  const consumedByLocation = useLocation({
    select: (location) =>
      Boolean((location.state as AssetDetailHistoryState).assetDetailTabsConsumed),
  });
  // While leaving, the location's flag belongs to the destination: report the
  // entry as consumed so the sync effect has nothing left to write.
  const tabSearchConsumed = leaving || consumedByLocation;
  const actions = useAssetDetailActions();
  const queryClient = useQueryClient();
  const { mutate: recordTouch } = useRecordAssetTouch();
  const {
    source,
    sourceId,
    sourceName,
    assetIds,
    currentIndex,
    rep,
    comp,
    v,
    t,
    te,
    ts,
    gj,
    parts,
    seg,
    lane,
    leftTab,
    rightTab,
  } = search;
  // Parsed once per link, so the player's range bar is not re-pushed on every render.
  const rangeParts = useMemo(() => (t !== undefined ? parseRangeParts(parts) : null), [t, parts]);

  // Record the visit for the "My Recent Assets" widget — once per asset open.
  // The loader has already ensured the asset is cached, so the display
  // snapshot (name + type) is read from the cache; fire-and-forget.
  useEffect(() => {
    const asset = queryClient.getQueryData<Asset>(assetDetailKeys.detail(assetId));
    recordTouch({
      assetId,
      action: 'viewed',
      name: asset?.name ?? '',
      assetType: asset?.type ?? '',
    });
  }, [assetId, queryClient, recordTouch]);

  // The navigation context comes from the address and nowhere else. An asset opened
  // without a `source` (the asset list, a related asset, a pasted link) has none, and
  // must not inherit the previous visit's: that is how an asset opened from the list
  // still read "Search Results" because the asset before it came from a search.
  useEffect(() => {
    actions.setNavigationContext(
      source
        ? {
            source,
            sourceId: sourceId || undefined,
            sourceName: sourceName || undefined,
            assetIds,
            currentIndex,
          }
        : null
    );
  }, [actions, source, sourceId, sourceName, assetIds, currentIndex]);

  // Push the deep link's Files-deck target into the store (same route → store
  // pattern as the navigation context above).
  //
  // Keyed on `assetId` as well as the target so navigating to a DIFFERENT asset
  // clears it: a representation id belongs to one asset, so carrying it across
  // would highlight nothing while still forcing the Files tab open. Same
  // reasoning as the executions surface dropping `step` once the user opens a
  // different run.
  // The deep-linked asset segment and lane hint. Keyed on `assetId` so a
  // different asset clears them: an extent names a place on ONE asset.
  useEffect(() => {
    const extent = seg ? parseExtentParam(seg) : null;
    if (!extent) {
      actions.setDeepLinkSegment(null, lane ?? null);
      return;
    }
    const ref = parseRef({ kind: 'asset_segment', assetId, extent });
    // Exact, from the canonical microseconds: float arithmetic on the rational would
    // turn 12.26 + 4.75 s into 17009.999… ms and floor it to the wrong millisecond.
    const window = extentWindowMs(extent);
    const focus = {
      assetId,
      refKey: refKey(ref),
      extent,
      kind: extent.kind,
      ...(extent.kind === 'time_range' && window
        ? { startMs: window[0], endMs: window[1] }
        : extent.kind === 'time_point' && window
          ? { startMs: window[0] }
          : extent.kind === 'page_range'
            ? { pageStart: extent.pageStart, pageEnd: extent.pageEnd }
            : extent.kind === 'region' && extent.frameTime
              ? { startMs: Number(rationalToMicroseconds(extent.frameTime) / 1000n) }
              : {}),
    };
    actions.setDeepLinkSegment(focus, lane ?? null);
    if (lane || extent.kind === 'time_range' || extent.kind === 'time_point') {
      actions.setActiveRightTab('segment-metadata');
    }
  }, [actions, assetId, seg, lane]);

  // A segment link with no explicit `t` opens AT the segment: seek to its in point and
  // highlight it to its out point. An explicit `t` (a merged search moment's best match)
  // still wins, with its own `te`.
  const segSeek = useMemo(() => {
    const extent = seg ? parseExtentParam(seg) : null;
    return extent ? extentSeekSeconds(extent) : null;
  }, [seg]);

  useEffect(() => {
    actions.setFocus(rep ? { representationId: rep, componentId: comp, version: v } : null);
    // An explicit tab is more specific than the legacy representation shortcut.
    // `setFocus` opens Files, so restore the named tab in the same effect.
    if (leftTab) actions.setActiveLeftTab(leftTab);
  }, [actions, assetId, rep, comp, v, leftTab]);

  const handleTabSearchChange = useCallback(
    (
      patch: { leftTab?: LeftPanelTabId; rightTab?: RightPanelTabId },
      options?: { replace?: boolean; consumed?: boolean }
    ) => {
      // A write requested mid-departure would be built against the destination
      // (see `leaving`); the entry it meant to patch is already history.
      if (leaving) return;
      void navigate({
        search: (previous) => ({ ...previous, ...patch }),
        state: (previous) => ({
          ...previous,
          assetDetailTabsConsumed: options?.consumed ?? false,
        }),
        replace: options?.replace,
      });
    },
    [leaving, navigate]
  );

  // Back means "where I came from" (a search, a collection, a canvas), not always the
  // asset list; a cold open falls back to the list.
  const handleBack = useNavigateBack({ to: '/assets' });

  // "Search Results" names the search the reader came from, not an empty search page.
  const handleBreadcrumbNavigate = (href: string) => {
    const target = href === '/search' ? (getLastSearchHref() ?? href) : href;
    void open({ href: target });
  };

  // Previous/next and the history dropdown stay inside the same origin, so they carry
  // it forward; otherwise the next asset would lose its breadcrumb and its position.
  const handleNavigateToAsset = (id: string) => {
    const index = assetIds?.indexOf(id) ?? -1;
    void open({
      to: '/assets/$assetId',
      params: { assetId: id },
      search: source
        ? {
            source,
            sourceId,
            sourceName,
            assetIds,
            currentIndex: index >= 0 ? index : undefined,
          }
        : {},
    });
  };

  const handleOpenEditor = () => {
    void open({
      to: '/assets/$assetId/edit',
      params: { assetId },
    });
  };

  return (
    <AssetDetailPage
      assetId={assetId}
      onBack={handleBack}
      onBreadcrumbNavigate={handleBreadcrumbNavigate}
      onNavigateToAsset={handleNavigateToAsset}
      onOpenEditor={handleOpenEditor}
      startSeconds={t ?? segSeek?.startSeconds}
      matchEndSeconds={t !== undefined ? te : segSeek?.endSeconds}
      rangeParts={rangeParts}
      rangeStartSeconds={t !== undefined && ts !== undefined && ts <= t ? ts : undefined}
      guestJoinsSeconds={t !== undefined ? gj : undefined}
      leftTab={leftTab}
      rightTab={rightTab}
      hasRepresentationFocus={Boolean(rep)}
      tabSearchConsumed={tabSearchConsumed}
      onTabSearchChange={handleTabSearchChange}
    />
  );
}
