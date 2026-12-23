/**
 * Where an identity appears, and for how long.
 *
 * A read of the folded contribution ledger, not a sum over the `appearances.people`
 * segment lane. The distinction matters to what this panel can honestly claim: the lane
 * says *when* somebody is on screen, and a client deriving *how much* from it would have
 * to read every segment of every version of every asset. The ledger is folded once per
 * run, which is also what makes a re-run replace rather than double — so the totals here
 * are stable across re-analysis of the same asset.
 *
 * **The tenant total and the per-asset sum can differ, and that is not a bug.** The
 * tenant row folds the whole ledger, including contributions from assets that have since
 * been deleted; the list below totals only the assets it is showing. Where they disagree
 * the difference is real history, so both are rendered rather than one being derived from
 * the other.
 *
 * Asset names are resolved per row, which is why each row is its own component: hooks
 * cannot be called inside a `map`, and an asset the caller cannot read still shows which
 * one it is rather than an empty row.
 */

import { clsx } from 'clsx';
import { Link } from '@/shared/components/navigation/spaceLinks';
import { useAsset } from '@/features/asset-detail/api/queries';
import { useI18n } from '@/i18n';
import { formatDuration } from '@/shared/utils';
import { useEntityRollups, type IdentityRollup } from '../api';

const cardClass = clsx(
  'surface-backdrop surface-noise border rounded-xl p-3',
  'bg-[var(--surface-bg)] border-[var(--surface-border)]'
);

/**
 * Screen time as a human duration.
 *
 * Rounds to whole seconds through `formatDuration`, which is locale-aware — a hardcoded
 * `Xm Ys` would read wrongly in French and would not abbreviate per locale. Sub-second
 * appearances are real (a still image is a zero-length range) and render as `0s`, which
 * is the honest answer rather than an empty cell.
 */
function screenTime(ms: number): string {
  return formatDuration(ms / 1000) || '0s';
}

/** One asset the identity appears in, labelled by the asset's name. */
function AppearanceRow({ rollup }: { rollup: IdentityRollup }) {
  const { t } = useI18n(['entities', 'common']);
  const { data: asset } = useAsset(rollup.dimensionId);
  // Fall back to the id: an asset the caller cannot read (deleted, or out of scope) still
  // shows *which* one it is instead of a blank row.
  const label = asset?.name || rollup.dimensionId;

  return (
    <li className={clsx(cardClass, 'flex items-center justify-between gap-3')}>
      <Link
        to="/assets/$assetId"
        params={{ assetId: rollup.dimensionId }}
        className="min-w-0 flex-1 truncate text-text hover:underline"
        title={label}
      >
        {label}
      </Link>
      <div className="flex shrink-0 items-center gap-4 text-sm text-text-secondary">
        <span title={t('ROLLUPS.SCREEN_TIME')}>{screenTime(rollup.totalScreenTimeMs)}</span>
        <span title={t('ROLLUPS.APPEARANCES')}>
          {/*
            `count` drives BOTH the plural form and the displayed number. An earlier version
            passed a pre-formatted string alongside it for locale grouping, which broke the
            repo-wide rule that a pluralised string must contain `{{count}}` — and the rule
            is right: appearance counts are in the tens, so grouping buys nothing, while a
            plural key that never shows its count is usually a mistake.
          */}
          {t('ROLLUPS.APPEARANCE_COUNT', { count: rollup.appearanceCount })}
        </span>
      </div>
    </li>
  );
}

export interface AppearancesSectionProps {
  entityId: string;
}

/**
 * The appearances panel for an identity.
 *
 * Renders nothing at all when the identity has no appearances AND the read failed or
 * returned nothing — a deployment that has never run face analysis should not grow an
 * empty panel on every person, and a 404 from a service that predates the route is the
 * same non-answer. An identity that genuinely has zero appearances but whose read
 * succeeded still shows the empty state, because "nobody has seen this person on screen"
 * is information.
 */
export function AppearancesSection({ entityId }: AppearancesSectionProps) {
  const { t } = useI18n(['entities', 'common']);
  const { data, isLoading, isError } = useEntityRollups(entityId);

  // A deployment without the rollup route, or without face analysis, gets no panel
  // rather than a permanent error card.
  if (isError) return null;

  const assets = data?.assets ?? [];
  const tenant = data?.tenant;
  const listedScreenTimeMs = assets.reduce((sum, row) => sum + (row.totalScreenTimeMs || 0), 0);

  return (
    <section className="space-y-2">
      <div className="flex items-center justify-between gap-3">
        <h2 className="text-sm font-semibold text-text">{t('ROLLUPS.TITLE')}</h2>
        {tenant ? (
          <p className="text-sm text-text-secondary">
            {t('ROLLUPS.SUMMARY', {
              screenTime: screenTime(tenant.totalScreenTimeMs),
              // `count` both selects the plural form and is the number shown — the
              // i18n suite requires every plural string to interpolate {{count}}.
              count: tenant.assetCount,
            })}
          </p>
        ) : null}
      </div>

      {isLoading ? (
        <p className="text-sm text-text-secondary">{t('LOADING')}</p>
      ) : assets.length === 0 ? (
        <p className="text-sm text-text-secondary">{t('ROLLUPS.EMPTY')}</p>
      ) : (
        <>
          <ul className="space-y-2">
            {assets.map((rollup) => (
              <AppearanceRow key={rollup.dimensionId} rollup={rollup} />
            ))}
          </ul>
          {/*
            Stated explicitly rather than silently reconciled. The tenant fold includes
            runs whose assets have since been deleted, so a shortfall here is real
            history — and a total that did not match the rows above would otherwise read
            as a bug in the numbers.
          */}
          {tenant && tenant.totalScreenTimeMs > listedScreenTimeMs ? (
            <p className="text-xs text-text-secondary">
              {t('ROLLUPS.UNLISTED_HINT', {
                screenTime: screenTime(tenant.totalScreenTimeMs - listedScreenTimeMs),
              })}
            </p>
          ) : null}
        </>
      )}
    </section>
  );
}
