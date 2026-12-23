/**
 * Asset times as the page shows them: wall-clock time of day for a live-source asset
 * whose timeline is on a real clock (see `shared/utils/wallClock.ts`), each surface's
 * own `mm:ss` otherwise.
 *
 * Display only. Seeks, `?t=` deep links and every stored time stay in asset time
 * (milliseconds or seconds from the timeline's `start`).
 *
 * The asset-detail page provides the asset's wall-clock origin once
 * ({@link AssetWallClockProvider}); a component that shows asset times asks for a
 * formatter with the asset id it shows. Outside the provider, or for another asset,
 * the formatter is the fallback, so a surface rendered alone keeps its own format.
 * Re-renders on a time-zone change through react-i18next (see `timeZone.ts`).
 */

import { createContext, useContext, useMemo, type ReactNode } from 'react';
import { useI18n } from '@/i18n';
import { preferredTimeZone } from '@/shared/utils/timeZone';
import { assetTimeFormatter, wallOriginMs } from '@/shared/utils/wallClock';
import { useAsset } from '../api/queries';

interface WallClock {
  assetId: string;
  /** The UTC instant (epoch ms) of the asset's time 0, or `null` without a wall clock. */
  originMs: number | null;
}

const WallClockContext = createContext<WallClock | null>(null);

/** Provides the page asset's wall-clock origin, read from its cache entry. */
export function AssetWallClockProvider({
  assetId,
  children,
}: {
  assetId: string;
  children: ReactNode;
}) {
  const { data: asset } = useAsset(assetId, { enabled: !!assetId });
  const timeline = asset?.mediaTimeline;
  const start = timeline?.start;
  const kind = timeline?.clock?.kind;
  const offsetSeconds = timeline?.clock?.offsetSeconds;
  const value = useMemo<WallClock>(
    () => ({
      assetId,
      originMs: wallOriginMs({ start, clock: kind ? { kind, offsetSeconds } : null }),
    }),
    [assetId, start, kind, offsetSeconds]
  );
  return <WallClockContext.Provider value={value}>{children}</WallClockContext.Provider>;
}

/** The asset's wall-clock origin (epoch ms), or `null`. */
export function useAssetWallOrigin(assetId: string | null | undefined): number | null {
  const clock = useContext(WallClockContext);
  return clock && assetId && clock.assetId === assetId ? clock.originMs : null;
}

/**
 * A formatter for asset times in ms: wall-clock `HH:MM:SS` when the asset has a wall
 * clock, else `fallback`. Pass a module-level `fallback` so the result is stable.
 */
export function useAssetTimeFormat(
  assetId: string | null | undefined,
  fallback: (ms: number) => string
): (ms: number) => string {
  // Subscribes to language and time-zone changes.
  useI18n();
  const origin = useAssetWallOrigin(assetId);
  const zone = preferredTimeZone();
  return useMemo(
    () => assetTimeFormatter(origin, fallback),
    // `zone`: a new formatter identity re-renders memoized readers in the new zone.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [origin, fallback, zone]
  );
}
