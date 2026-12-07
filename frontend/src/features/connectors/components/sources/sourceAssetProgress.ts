/**
 * How far a watched source's asset has got, read from the asset itself.
 *
 * The connector only publishes events and the TAMS pipelines write the
 * asset's timeline and its derived assets, so "Derived assets up to", "Analysed up to" and
 * the timeline's head come from `GET /assets/{assetId}`, not from the connector's row:
 * the latest `until` across `derivedRanges`, the
 * timeline's `windowCursor` and its `head`. One cached read per asset, shared by every
 * cell of the row.
 */

import { useAsset } from '@/features/assets/api';
import type { DerivedRange, MediaTimeline } from '@/features/asset-detail/types/asset.types';

export interface SourceAssetProgress {
  /** The latest end any derivation rule's derived assets were registered up to (ns). */
  derivedUntil: string | null;
  /** How far the source has been announced for analysis (ns). */
  analysedUntil: string | null;
  /** How far the asset's timeline reaches (ns). */
  timelineHead: string | null;
  /** Where the asset's timeline starts (ns). */
  timelineStart: string | null;
  /** Per derivation rule, the span its derived assets were registered over. */
  derivedRanges: DerivedRange[];
}

const NS_PER_SECOND = 1_000_000_000n;

function toBigInt(ns: string | null | undefined): bigint | null {
  if (!ns || !/^(0|[1-9][0-9]*)$/.test(ns)) return null;
  return BigInt(ns);
}

/**
 * Whether the source's published media is more than one derived range ahead of the
 * derived assets registered for it: the pipeline
 * that registers them is behind or failing. The range that is still open may hold up to
 * one interval of media, so only more than that is a backlog; before any range is
 * registered, the first one may open up to an interval after the timeline starts.
 */
export function eventsWaiting(
  publishedHead: string | null | undefined,
  derivedUntil: string | null | undefined,
  timelineStart: string | null | undefined,
  intervalSeconds: number | null | undefined
): boolean {
  const head = toBigInt(publishedHead);
  if (head === null || !intervalSeconds || intervalSeconds <= 0) return false;
  const interval = BigInt(Math.trunc(intervalSeconds)) * NS_PER_SECOND;
  const until = toBigInt(derivedUntil);
  if (until !== null) return head - until > interval;
  const start = toBigInt(timelineStart);
  return start !== null && head - start > 2n * interval;
}

/** The latest `until` across a source asset's derived ranges, compared as integers. */
export function latestUntil(ranges: readonly DerivedRange[] | null | undefined): string | null {
  let latest: bigint | null = null;
  for (const range of ranges ?? []) {
    try {
      const until = BigInt(range.until);
      if (latest === null || until > latest) latest = until;
    } catch {
      // A malformed position is skipped rather than shown.
    }
  }
  return latest === null ? null : latest.toString();
}

/** A source's derived-range length in seconds, when its settings divide it at an interval. */
export function derivationIntervalSeconds(
  config: Record<string, unknown> | null | undefined
): number | null {
  if (!config || config.derivationMethod !== 'interval') return null;
  const seconds = Number(config.derivationEverySeconds);
  return Number.isFinite(seconds) && seconds > 0 ? seconds : null;
}

export function useSourceAssetProgress(assetId: string | null | undefined): SourceAssetProgress {
  const { data } = useAsset(assetId ?? null, { enabled: Boolean(assetId) });
  const asset = data as
    { mediaTimeline?: MediaTimeline | null; derivedRanges?: DerivedRange[] | null } | undefined;
  return {
    derivedUntil: latestUntil(asset?.derivedRanges),
    analysedUntil: asset?.mediaTimeline?.windowCursor ?? null,
    timelineHead: asset?.mediaTimeline?.head ?? null,
    timelineStart: asset?.mediaTimeline?.start ?? null,
    derivedRanges: asset?.derivedRanges ?? [],
  };
}
