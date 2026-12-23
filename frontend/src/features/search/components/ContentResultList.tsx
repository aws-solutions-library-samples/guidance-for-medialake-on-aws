/**
 * ContentResultList — the blended result grid: assets and timeline moments, one
 * relevance order.
 *
 * The two kinds are interleaved because their BM25 scores are comparable by construction
 * (one index, one population, one IDF), so re-grouping them into "assets" and "moments"
 * sections here would throw away the only thing the unified projection bought. The grid
 * dispatches on each row's `documentKind` instead.
 *
 * GRID, NOT LIST — AND WHY THAT CHANGED
 * This used to be a fixed-height horizontal LIST, on the premise that "a moment has
 * nothing to put in a grid cell". That premise was false: a pipeline-transcoded video
 * carries a `still/filmstrip` WebVTT (one frame per second on the corpus asset), so a
 * moment has a poster — the frame nearest its in point. With a poster, a moment is a
 * card like any other, and one grid renders both kinds as one visual system.
 *
 * The switch is load-bearing, not cosmetic: `VirtualCardList` uses FIXED row heights
 * (96/112/136 px) with no measurement, which a 16:9 poster cannot fit. `VirtualCardGrid`
 * measures rows against a deterministic estimate, which stays stable only because
 * `CardMedia` locks the aspect ratio so an image load never resizes the box.
 *
 * Deliberately NOT routed through `AssetShowcase`: its table/compact view modes,
 * client-side stable sort and favorites merge are all asset-shaped.
 */

import { useCallback, useMemo, useState } from 'react';
import { useNavigate } from '@/shared/components/navigation/spaceLinks';
import { clsx } from 'clsx';
import {
  AssetCard,
  CardConfigProvider,
  CardGridSkeleton,
  SegmentCard,
  VirtualCardGrid,
  useAssetCardActions,
  useAssetRangeSelectionController,
  useAssetStatusLive,
  type SegmentCardAction,
  type SegmentCardData,
} from '@/shared/components/cards';
import { transformSearchResultToCardData } from '@/features/assets/utils/transformAsset';
import { useI18n } from '@/i18n';
import { ExtentSchema, serializeExtentParam } from '@/shared/types/ref';
import { useAssetPlayback } from '@/features/asset-detail/api/playback';
import { useMomentPoster, useMomentPosterPrefetch } from '../api/momentPoster';
import {
  hasSemanticMoment,
  hitStartSeconds,
  isMomentItem,
  rendersAsMoment,
  type AssetSearchItem,
  type ContentSearchItem,
  type MomentContributor,
  type MomentSearchItem,
  type MomentLikeItem,
} from '../types';

/**
 * One grid row: a stable id plus the hit it came from.
 *
 * The id is NOT uniformly `docId`. An asset row is keyed on `assetId` because that is
 * what selection, favorites, the asset bin and live status patching all match on —
 * keying it on `docId` (`"{tenant}:{assetId}"`) would break every one of them silently.
 * A moment row is keyed on `docId`, which is the only globally unique thing it has:
 * `assetId` is shared with the asset and its every other segment, so using it would let
 * `dedupeById` collapse a page of moments down to one row per asset.
 */
export interface ContentResultRow {
  id: string;
  item: ContentSearchItem;
}

/**
 * Where a row opens. Pure — exported for tests.
 *
 * Both kinds open the owning ASSET; a moment's own document id is not addressable.
 * What a moment adds is `?t=` — its in point, in seconds — so the asset opens AT the
 * matched moment. Landing at 0:00 and leaving the user to find the transcript line
 * again by hand would throw away most of the value of having searched for it.
 *
 * **A semantic moment is a moment even though its kind says `asset`.** A vector lane
 * joins its clips to the asset document, so the row arrives labelled `asset` and
 * `isMomentItem` cannot see it; `hitStartSeconds` is the shared rule that can. Reading
 * the kind alone here is what sent every semantic result to 0:00.
 *
 * `te` carries the merged span's OUT point so the detail view can highlight the whole
 * moment, while `t` is the best clip's start inside it — seeking to the span's start
 * would drop the user before the part that actually matched.
 *
 * A moment without a usable interval gets no `t` at all rather than `t=NaN`: an
 * unparseable offset fails the asset route's search-param validation and takes the whole
 * navigation down with it.
 */
export interface ResultRowSearch {
  source: 'search';
  t?: number;
  te?: number;
  /** The moment's extent (`serializeExtentParam`) — its identity, separate from the seek. */
  seg?: string;
  /** The lane to show, from the top contributor. A hint; see the asset route. */
  lane?: string;
}

export function resultRowTarget(item: ContentSearchItem): {
  to: '/assets/$assetId';
  params: { assetId: string };
  search: ResultRowSearch;
} {
  const start = hitStartSeconds(item);
  const endSeconds = hasSemanticMoment(item) ? item.endMs / 1000 : undefined;
  const search: ResultRowSearch = { source: 'search' };
  if (start !== undefined) search.t = start;
  // Only when it is AFTER the seek point — a span that ended before where the player
  // opens would render as a highlight the playhead has already passed.
  if (endSeconds !== undefined && start !== undefined && endSeconds > start) {
    search.te = endSeconds;
  }
  // The moment's IDENTITY: the extent the merge produced, so the page can select
  // the rows that overlap it and the URL names a place rather than a timestamp. `t`/`te`
  // stay as the seek-and-highlight pair — a merged moment opens at its best match, not at
  // the extent's start. A semantic moment has no row and so no lane to hint.
  const extent = momentExtent(item);
  if (extent) {
    search.seg = extent;
    const lane = isMomentItem(item) ? topContributorNamespace(item) : undefined;
    if (lane) search.lane = lane;
  }
  return { to: '/assets/$assetId', params: { assetId: item.assetId }, search };
}

/** The `seg` param for a moment's interval, or undefined when it has no usable one. */
function momentExtent(item: ContentSearchItem): string | undefined {
  const isMoment = isMomentItem(item) || hasSemanticMoment(item);
  if (!isMoment) return undefined;
  const { startMs, endMs } = item as { startMs?: number; endMs?: number };
  if (!Number.isFinite(startMs) || (startMs as number) < 0) return undefined;
  const start = { value: startMs as number, rate: 1000 };
  if (Number.isFinite(endMs) && (endMs as number) > (startMs as number)) {
    const extent = ExtentSchema.safeParse({
      kind: 'time_range',
      timeRange: {
        start_time: start,
        duration: { value: (endMs as number) - (startMs as number), rate: 1000 },
      },
    });
    return extent.success ? serializeExtentParam(extent.data) : undefined;
  }
  const point = ExtentSchema.safeParse({ kind: 'time_point', time: start });
  return point.success ? serializeExtentParam(point.data) : undefined;
}

/** The lane of the highest-scoring contributor, else the row's own namespace. */
function topContributorNamespace(item: MomentSearchItem): string | undefined {
  const best = (item.contributors ?? []).reduce<MomentContributor | undefined>(
    (top, c) => (top === undefined || (c.score ?? -Infinity) > (top.score ?? -Infinity) ? c : top),
    undefined
  );
  return best?.namespace ?? item.namespace ?? undefined;
}

/**
 * Project blended hits onto keyed rows. Pure — exported for tests.
 *
 * A moment with no `docId` falls back to a namespace/segment composite rather than to
 * the asset id, so two moments from the same asset can never share a key.
 *
 * A SEMANTIC moment needs the same treatment for a different reason: several moments of
 * one asset share both `assetId` AND `docId` — they render from the same asset document
 * and are told apart only by their spans — so keying on either would let `dedupeById`
 * collapse a page of distinct moments down to one row per asset, which is precisely the
 * per-asset view that per-segment retrieval exists to replace.
 */
export function toResultRows(items: readonly ContentSearchItem[]): ContentResultRow[] {
  return items.map((item, index) => {
    if (hasSemanticMoment(item)) {
      return { id: `${item.assetId}:${item.startMs}-${item.endMs}`, item };
    }
    if (!isMomentItem(item)) return { id: item.assetId, item };
    const fallback = [item.assetId, item.namespace, item.segmentId ?? index].join(':');
    return { id: item.docId || fallback, item };
  });
}

/**
 * Project a moment hit onto the card's data shape. Pure — exported for tests.
 *
 * Positions stay RAW MILLISECONDS: the card decides how a position reads, because
 * that depends on the owning asset's timebase (SMPTE for video at its real rate,
 * millisecond media time for audio). Pre-formatting here would bake in a format
 * chosen without knowing the rate — which is how `?? 25` happened elsewhere.
 */
export function toSegmentCardData(item: MomentSearchItem, id: string): SegmentCardData {
  return {
    id,
    assetId: item.assetId,
    assetTitle: item.assetTitle,
    assetType: item.assetType,
    // `label` is the segment's own text (a transcript line); `notes` is the longer
    // form some lanes write instead. One of the two is what actually matched.
    text: item.label || item.notes || '',
    startMs: item.startMs,
    endMs: item.endMs,
    namespace: item.namespace,
    // Provenance for the asset-segment ref: only when the row is ONE lane row.
    // A merged moment stands for several rows and carries none here.
    sourceRowId: item.merged ? undefined : item.segmentId,
    sourceVersion: item.merged ? undefined : item.namespaceVersion,
    speaker: item.speaker,
    confidence: item.confidence,
    merged: item.merged,
    contributorCount: item.contributors?.length,
    contributingNamespaces: item.contributingNamespaces,
    asset: item.owningAsset
      ? transformSearchResultToCardData({
          ...item.owningAsset,
          documentKind: 'asset',
          docId: item.assetId,
          assetId: item.owningAsset.assetId ?? item.assetId,
        })
      : undefined,
  };
}

/**
 * Project a SEMANTIC moment onto the same card shape. Pure — exported for tests.
 *
 * A semantic moment renders as a MOMENT card, not an asset card, and the reason is the
 * poster: `MomentRow` resolves the frame at `startMs`, so the card shows the actual frame
 * that matched. On an asset card the same hit would show the asset's generic thumbnail —
 * the user would be told a moment matched and shown a picture of something else.
 *
 * `text` is deliberately EMPTY. A clip vector carries no words: it matched on pixels, on
 * waveform, or on a transcript it does not return. Every other field on this shape is
 * either genuinely absent (`namespace`, `speaker` — a vector lane has neither) or would be
 * an invention. The card already renders the time range from `startMs`/`endMs`, which is
 * the thing there is to say.
 *
 * `merged`/`contributorCount` come from the SPAN merge: several abutting clips of one
 * continuous passage become one row whose `contributors` are those clips. Never from
 * `semanticMoment.clipCount`, which is the ASSET's clip total, not this moment's.
 */
export function toSemanticCardData(
  item: AssetSearchItem & { startMs: number; endMs: number },
  id: string
): SegmentCardData {
  return {
    id,
    assetId: item.assetId,
    assetTitle: item.title,
    assetType: item.assetType,
    text: '',
    startMs: item.startMs,
    endMs: item.endMs,
    merged: Boolean(item.merged) && (item.contributors?.length ?? 0) > 1,
    contributorCount: item.contributors?.length,
    // A semantic moment IS its asset's document, so the asset card facts are already here.
    asset: transformSearchResultToCardData(item),
  };
}

/**
 * A moment card, with its poster, timebase and (on demand) playable proxy resolved
 * for its owning asset.
 *
 * Split into its own component because the resolution is a HOOK and a moment row is
 * rendered inside `renderCard` — calling a hook there would break the rules of hooks
 * and, worse, change hook order as the virtualizer mounts and unmounts rows.
 *
 * PLAYBACK RESOLVES LAZILY. `useAssetPlayback` is gated on `wantsPlayback`, which
 * only a press sets, so a page of 24 moments issues zero playback resolves until
 * someone actually asks to hear one. The idiom is `VideoRenderer`'s — it gates the
 * same hook on whether it already holds a URL.
 *
 * The proxy URL cannot come from the asset record: `transformApiAsset` derives
 * `url` through `extractManagedMediaPath`, which requires `location.origin ===
 * 'managed'`, and the wire location carries no `origin` field at all — so that
 * derivation yields `undefined` for every asset. The resolve endpoint is the
 * supported path and is what the asset-detail player itself uses.
 */
function SegmentResultCard({
  item,
  rowId,
  getSegmentActions,
  onPress,
}: {
  item: MomentLikeItem;
  rowId: string;
  getSegmentActions: (data: SegmentCardData) => SegmentCardAction[];
  onPress: () => void;
}) {
  // The MATCHED frame, not the span's first frame. For a merged semantic moment those
  // differ: `startMs` opens the highlight, `hitStartSeconds` is the best clip inside it,
  // and a poster taken from the span's start would show a frame that did not match. For a
  // segment document the two are the same value, so this is a no-op there. Falls back to
  // the row's own `startMs` — which the hook accepts as undefined — rather than to 0,
  // because frame 0 is a real frame and would look like a confident wrong answer.
  const hitStart = hitStartSeconds(item);
  const posterAtMs = hitStart !== undefined ? hitStart * 1000 : item.startMs;
  const poster = useMomentPoster(item.assetId, posterAtMs);
  const [wantsPlayback, setWantsPlayback] = useState(false);
  const { data: playback } = useAssetPlayback(wantsPlayback ? item.assetId : undefined, undefined, {
    tams: true,
  });
  const requestPlay = useCallback(() => setWantsPlayback(true), []);
  const navigate = useNavigate();
  /*
    "Details" opens the MOMENT — the same target a press on the card resolves through
    `resultRowTarget` (best-clip seek, span highlight, extent and lane). The segment actions
    already open at the segment; this rewrite keeps the two routes out of one card landing
    on the same frame when the row is a merged or semantic moment whose seek point differs
    from its extent's start.
  */
  const momentActions = useCallback(
    (data: SegmentCardData) =>
      getSegmentActions(data).map((action) =>
        action.placement === 'primary'
          ? { ...action, onAction: () => void navigate(resultRowTarget(item)) }
          : action
      ),
    [getSegmentActions, navigate, item]
  );

  return (
    <SegmentCard
      data={
        hasSemanticMoment(item) ? toSemanticCardData(item, rowId) : toSegmentCardData(item, rowId)
      }
      posterUrl={poster.imageUrl}
      thumbnailVttUrl={poster.filmstripUrl}
      frameRate={poster.frameRate}
      // Offered on the asset KIND, which the row already carries. Only a timed
      // visual asset has a viewing proxy to seek into.
      canPlay={item.assetType === 'video'}
      // A live-source asset's moment plays its TAMS source from the in point, which needs
      // the asset's origin; without one there is nothing to place the moment on.
      mediaUrl={
        (playback?.source ? playback.source.originSeconds != null : true)
          ? playback?.url || undefined
          : undefined
      }
      mediaFormat={playback?.format || undefined}
      mediaTamsOriginSeconds={playback?.source?.originSeconds ?? undefined}
      onRequestPlay={requestPlay}
      getSegmentActions={momentActions}
      onPress={onPress}
    />
  );
}

export interface ContentResultListProps {
  items: readonly ContentSearchItem[];
  isLoading?: boolean;
  hasNextPage?: boolean;
  isFetchingNextPage?: boolean;
  onLoadMore?: () => void;
  /** Rendered when a settled search returned nothing. */
  emptyState?: React.ReactNode;
  /**
   * Record a result open.
   *
   * `position` is the row's index in the FLATTENED list, which is what `items` already is — a
   * page-local index would record a click on the first row of page 3 as position 0 and silently
   * invalidate every position-based metric.
   */
  onResultOpen?: (docId: string, position: number, documentKind?: string) => void;
  className?: string;
}

export function ContentResultList({
  items,
  isLoading = false,
  hasNextPage = false,
  isFetchingNextPage = false,
  onLoadMore,
  emptyState,
  onResultOpen,
  className,
}: ContentResultListProps) {
  const { t } = useI18n(['search']);
  const navigate = useNavigate();

  // Live status frames patch cached lists in place. `patchCachedAsset` matches on
  // `assetId`, so it reaches a matched asset's moment rows too — which is right: a
  // segment carries its owning asset's status.
  useAssetStatusLive();

  // Real mutations for the asset rows, plus the dialogs they open (hosted once here).
  const resultAssetIds = useMemo(() => items.map((item) => item.assetId), [items]);
  const { getActions, getSegmentActions, dialogs } = useAssetCardActions('search', resultAssetIds);
  const baseSelectionController = useAssetRangeSelectionController<ContentResultRow>();

  const rows = useMemo(() => toResultRows(items), [items]);
  const assetRowIds = useMemo(
    () => rows.filter((row) => !rendersAsMoment(row.item)).map((row) => row.id),
    [rows]
  );
  // The virtual grid owns the blended reading order, but asset selection must never
  // observe a moment id. Delegate modifier handling with the asset-only order so
  // additive ranges preserve their semantics without transiently selecting moments.
  const selectionController = useMemo(
    () => ({
      handlePress: (
        item: ContentResultRow,
        event: Parameters<typeof baseSelectionController.handlePress>[1]
      ) =>
        rendersAsMoment(item.item)
          ? false
          : baseSelectionController.handlePress(item, event, assetRowIds),
    }),
    [assetRowIds, baseSelectionController]
  );

  // Warm the per-asset reads ONCE per distinct asset on the page.
  //
  // Fifteen moments from two files are two asset reads, not fifteen. Without this the
  // fan-out is still per asset (every hook is keyed by `assetId`), but it starts when
  // each card mounts, so a scroll produces a stagger of requests instead of two.
  const momentAssetIds = useMemo(
    () =>
      Array.from(new Set(rows.filter((r) => rendersAsMoment(r.item)).map((r) => r.item.assetId))),
    [rows]
  );
  useMomentPosterPrefetch(momentAssetIds);

  const openRow = (row: ContentResultRow) => {
    // Telemetry BEFORE the navigation, and deliberately not awaited: the emitter is
    // fire-and-forget, so recording first costs nothing and guarantees the click is captured
    // even if the navigation unmounts this list immediately.
    const index = rows.indexOf(row);
    const docId = (row.item as { docId?: string }).docId;
    if (onResultOpen && docId && index >= 0) {
      onResultOpen(docId, index, (row.item as { documentKind?: string }).documentKind);
    }
    void navigate(resultRowTarget(row.item));
  };

  // The provider wraps EVERY return path, not just the populated grid.
  //
  // `CardGridSkeleton` and `VirtualCardGrid` both call `useCardConfig`, which throws
  // when it finds no provider. Returning the skeleton before the provider was mounted
  // therefore crashed the whole search page into its error boundary — on the FIRST
  // render of every blended query, because the first render is always the loading one.
  return (
    // Vertical orientation is pinned; the aspect ratio is NOT. Orientation decides
    // whether both kinds can share one grid at all, so it cannot be a preference here.
    // The aspect ratio is a real preference and both card families read it from this
    // config, so an asset card and a moment card stay the same shape as each other
    // whatever the user picks.
    <CardConfigProvider screenContext="search" orientation="vertical">
      {isLoading ? (
        <CardGridSkeleton variant="full" />
      ) : rows.length === 0 ? (
        <>{emptyState ?? null}</>
      ) : (
        <div className={clsx('w-full', className)}>
          <VirtualCardGrid
            items={rows}
            aria-label={t('RESULTS.LIST_LABEL')}
            hasNextPage={hasNextPage}
            isFetchingNextPage={isFetchingNextPage}
            onLoadMore={onLoadMore}
            onOpen={openRow}
            selectionController={selectionController}
            renderCard={(row, onPress) =>
              rendersAsMoment(row.item) ? (
                // Plain open, NOT the grid's modifier-aware handler: cmd/shift on a
                // moment would add its document id to the asset selection.
                <SegmentResultCard
                  item={row.item}
                  rowId={row.id}
                  getSegmentActions={getSegmentActions}
                  onPress={() => openRow(row)}
                />
              ) : (
                <AssetCard
                  data={transformSearchResultToCardData(row.item)}
                  getActions={getActions}
                  onPress={onPress}
                  selectable
                />
              )
            }
          />
          {dialogs}
        </div>
      )}
    </CardConfigProvider>
  );
}
