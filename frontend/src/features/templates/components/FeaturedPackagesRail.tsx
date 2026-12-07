/**
 * `FeaturedPackagesRail` — the package strip above the catalog table.
 *
 * ## Its own query, on purpose
 *
 * The rail asks for `content_type=package` sorted `recent`, capped at
 * {@link RAIL_MAX_PACKAGES}. It does not filter the table's page down to packages,
 * because the table's query carries the user's search text, facet selections and
 * sort — so a rail derived from it would empty out the moment someone typed, which
 * is exactly when a "here is somewhere to start" surface is most useful. The rail
 * is a fixed editorial strip; the table is the operational answer. Two questions,
 * two queries.
 *
 * The extra request is cheap and mostly free in practice: same 60s `staleTime` as
 * the listing, and the key is stable because nothing on the page feeds it.
 *
 * ## Sorted `recent`
 *
 * There is no "featured" flag on a package — `Package` has no such field — so
 * "featured" is spelled as *most recently published*. That is the closest honest
 * proxy the model supports, and it is self-maintaining: shipping a package puts it
 * at the front without anyone curating a list. A real curated order would mean a
 * new field, a projection change and a reindex.
 *
 * ## Withdrawn when degraded
 *
 * The degraded listing reads the base table, cannot order by publication date, and
 * issues no imports read at all — so a "featured" strip would be an arbitrary page
 * of packages with every Imported badge silently missing. The table still lists
 * every package, and `DegradedBanner` names what was withdrawn.
 */
import { useI18n } from '@/i18n';
import { CardRail } from '@/shared/components/ui/card-rail';

import { useCatalogList } from '../api';
import { entryId, type CatalogEntry } from '../types';
import { PackageCard } from './PackageCard';

/** See the module doc: a discovery strip, not an inventory. */
export const RAIL_MAX_PACKAGES = 12;

/**
 * Card widths. Narrower than the first cut: the cards carry a name, two lines of
 * description and a chip row, and at 22rem that left a lot of empty card. One card
 * plus a sliver of the next on a phone, four across a desktop content column. The
 * sliver is the affordance — it is what says "this scrolls" without an instruction.
 */
const CARD_WIDTH = 'w-[80vw] sm:w-64 xl:w-72';

/**
 * Floor for the cloned run, in cards.
 *
 * A floor only: `CardRail` measures the viewport and grows this to whatever keeps
 * the cloned run at least one viewport wide, which is what makes the loop seam
 * reachable at all. Passing a fixed count is how the rail failed to loop on a wide
 * window — 4 cards of clones into a 1452px viewport stopped 252px short of the
 * seam. Kept as a floor so a narrow window still clones enough to cover the
 * visible cards.
 */
const CARDS_PER_PAGE = 4;

export interface FeaturedPackagesRailProps {
  /** The anchor id of the full table, for the "browse all" hand-off. */
  browseAllHref: string;
}

export function FeaturedPackagesRail({ browseAllHref }: FeaturedPackagesRailProps) {
  const { t } = useI18n('templates');

  const { data } = useCatalogList({
    facets: { content_type: ['package'] },
    sort: 'recent',
    pageSize: RAIL_MAX_PACKAGES,
  });

  const firstPage = data?.pages[0];
  // The rail's own listing can degrade independently of the table's. When it does,
  // it withdraws rather than showing an unordered page with no import state.
  if (!firstPage || firstPage.summary.degraded) return null;

  const packages: CatalogEntry[] = firstPage.items.slice(0, RAIL_MAX_PACKAGES);
  if (packages.length === 0) return null;

  return (
    <div data-onboarding="templates-featured">
      <CardRail
        items={packages}
        keyOf={entryId}
        label={t('templates:CATALOG.RAIL.TITLE')}
        cardsPerPage={CARDS_PER_PAGE}
        itemClassName={CARD_WIDTH}
        renderItem={(entry) => <PackageCard entry={entry} />}
      />
      <a
        href={browseAllHref}
        className="text-text-secondary hover:text-text mt-1 inline-block text-xs underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
      >
        {t('templates:CATALOG.RAIL.BROWSE_ALL')}
      </a>
    </div>
  );
}
