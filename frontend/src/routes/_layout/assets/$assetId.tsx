/**
 * Asset Detail Route
 *
 * Route component for viewing individual asset details.
 * Uses validated search params via Zod and route loader for data prefetching.
 *
 * @requirements 1.1
 */

import { createFileRoute, useLocation, useNavigate, useRouterState } from '@tanstack/react-router';
import { useNavigateBack } from '@/shared/components/navigation';
import { useCallback, useEffect, useMemo } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { z } from 'zod';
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
import {
  LEFT_PANEL_TAB_IDS,
  RIGHT_PANEL_TAB_IDS,
  type LeftPanelTabId,
  type RightPanelTabId,
} from '@/features/asset-detail/constants';
import { fetchAsset } from '@/features/asset-detail/api/queries';
import { warmAssetPlayback } from '@/features/asset-detail/utils/warmAssetPlayback';
import type { Asset } from '@/features/asset-detail/types';
import { useRecordAssetTouch } from '@/features/me/api/meHooks';
import { getLastSearchHref } from '@/features/search/lastSearchHref';

interface AssetDetailHistoryState {
  assetDetailTabsConsumed?: boolean;
}

export const assetDetailSearchSchema = z.object({
  source: z.enum(['search', 'collection', 'workflow', 'direct']).optional(),
  sourceId: z.string().optional(),
  sourceName: z.string().optional(),
  assetIds: z
    .union([z.string(), z.array(z.string())])
    .transform((value) => (typeof value === 'string' ? value.split(',') : value))
    .optional(),
  currentIndex: z.coerce.number().optional(),
  leftTab: z.enum(LEFT_PANEL_TAB_IDS).optional().catch(undefined),
  rightTab: z.enum(RIGHT_PANEL_TAB_IDS).optional().catch(undefined),
  /**
   * Deep link into the Files deck: `?rep=…&comp=…&v=…`.
   *
   * Sharing "look at this proxy" is the point — a link that only opens the asset
   * leaves the recipient hunting through every representation for the one the
   * sender meant. Mirrors the step deep link on the executions/canvas routes
   * (`?executionId=&step=&tab=`), including its tolerance: a target that no
   * longer resolves falls through to the normal view rather than erroring.
   */
  rep: z.string().optional(),
  comp: z.string().optional(),
  v: z.string().optional(),
  /**
   * Start playback at this offset, in SECONDS: `?t=42.5`.
   *
   * What makes a moment search result useful. A blended search returns timed
   * moments — a transcript line, a shot — and opening the asset at the top left
   * the user to find the moment again by hand, which is most of the value of
   * having searched for it. Seconds rather than milliseconds because that is what
   * the player's seek takes and what every other media URL on the web uses, so a
   * hand-edited link behaves the way someone expects.
   *
   * Tolerant like the Files deck deep link above: an offset past the end of the
   * media is clamped by the player rather than erroring, and an absent one simply
   * opens at the start.
   */
  t: z.coerce.number().min(0).optional(),
  /**
   * The matched moment's OUT point, in seconds: `?t=12.5&te=18.25`.
   *
   * Companion to `t`, and only meaningful with it. `t` says where to open; this says how
   * far the match extends, so the player can mark the span rather than just jumping into
   * the middle of it. A user who lands mid-passage with no highlight cannot tell how much
   * of what they are hearing is the thing they searched for.
   *
   * A semantic moment can be several abutting clips merged into one continuous passage,
   * which is why the span is carried rather than derived from a fixed clip width — the
   * width is an encoder detail and the merged length is the answer.
   *
   * Ignored unless it is greater than `t`: a span ending before the seek point would draw
   * a highlight the playhead has already passed, which reads as a bug rather than as
   * missing data.
   */
  te: z.coerce.number().min(0).optional(),
  /**
   * Where the linked range begins when the player opens later than that, in seconds: an
   * interview link opens at the guest's first turn (`t`) while its bar still covers the
   * lead-in from `ts`. Used only when `ts <= t` and `te > ts`.
   */
  ts: z.coerce.number().min(0).optional(),
  /**
   * The guest's first turn, in seconds, drawn as a "guest joins" mark on the range bar.
   * Used only inside the range (`ts`, or `t`, up to `te`).
   */
  gj: z.coerce.number().min(0).optional(),
  /**
   * The parts of a joined interview, `start-end` pairs in seconds, comma separated:
   * `?t=162.58&te=900&parts=162.58-400,520-900`. The player marks each part in its
   * scrubber (the ad breaks are the gaps between them), and the bar is labelled as an
   * interview. Dropped when it holds no usable part.
   */
  parts: z
    .string()
    .max(512)
    .optional()
    .transform((text) => (text && parseRangeParts(text) ? text : undefined)),
  /**
   * The asset segment this link names, as `serializeExtentParam` spells it
   * (`seg=t:12.5-18.25`, `seg=p:8`, `seg=g:3-4`, `seg=r:x,y,w,h@8`).
   *
   * Identity, separate from where to SEEK: a merged search moment opens at its best
   * match (`t`) while `seg` is the whole extent, and the Segment Metadata tab selects the
   * rows overlapping it. Malformed text is treated as absent rather than failing the
   * navigation, like `t`.
   */
  seg: z
    .string()
    .optional()
    .transform((text) => (text && parseExtentParam(text) ? text : undefined)),
  /**
   * A lane to show for this link, by namespace. A HINT: the lane's production bar is
   * mounted over the budget and over a hidden 👁 state (without changing the saved
   * preference), and the tab opens on it. A lane the asset lacks mounts nothing.
   */
  lane: z.string().min(1).max(128).optional(),
});

export const Route = createFileRoute('/_layout/assets/$assetId')({
  validateSearch: assetDetailSearchSchema,
  loader: async ({ context: { queryClient }, params: { assetId } }) => {
    const asset = await queryClient.ensureQueryData({
      queryKey: assetDetailKeys.detail(assetId),
      queryFn: () => fetchAsset(assetId),
    });
    // Omakase only for an asset that plays in it (a video or a live source).
    warmAssetPlayback(queryClient, asset);
  },
  // The loader throws for an absent/denied asset, so a DEEP LINK never
  // reaches AssetDetailPage's own error state. The generic "Page Not Found"
  // card is about pages, not assets — AssetDetailError names both real
  // possibilities (deleted/mistyped vs no access; the API deliberately
  // answers a uniform 403 for either) and offers the way back.
  errorComponent: AssetDetailRouteError,
  component: AssetDetailRoute,
});

function AssetDetailRouteError({ error, reset }: { error: Error; reset: () => void }) {
  const navigate = useNavigate();
  return (
    <AssetDetailError error={error} onRetry={reset} onBack={() => navigate({ to: '/assets' })} />
  );
}

function AssetDetailRoute() {
  const { assetId } = Route.useParams();
  const navigate = Route.useNavigate();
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
      !state.pendingMatches.some(
        (match) =>
          match.routeId === Route.id && (match.params as { assetId?: string }).assetId === assetId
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
  } = Route.useSearch();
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
    void navigate({ href: target });
  };

  // Previous/next and the history dropdown stay inside the same origin, so they carry
  // it forward; otherwise the next asset would lose its breadcrumb and its position.
  const handleNavigateToAsset = (id: string) => {
    const index = assetIds?.indexOf(id) ?? -1;
    navigate({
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
    navigate({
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
