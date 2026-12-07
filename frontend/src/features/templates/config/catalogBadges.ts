/**
 * The three catalog badges, resolved from server state.
 *
 * Each badge is a **render of a state the server already decided**, never a
 * client-side eligibility check. `region_restricted` in particular is the
 * stored `availability_state`, not a comparison of the entry's `allowed_regions`
 * against a deployment region — recomputing that here would be a second copy of
 * the server's region gate, and the two would drift.
 *
 * The three are separated on **three axes** so two badges on one row still
 * resolve without colour: hue (tier), glyph, and row treatment.
 *
 * | Badge | Tier | Glyph | Row treatment |
 * |---|---|---|---|
 * | Imported | success | dot + external arrow | normal |
 * | Deprecated | warning | warning triangle | decoration dimmed, ranked last |
 * | Region restricted | neutral | globe | normal, full opacity, clickable |
 *
 * `imported` is declared here but never produced yet: the fact is a tenant import
 * record, which the import flow creates. Declaring it now means that change
 * adds a value to a list rather than reshaping the row.
 */
import type { StatusTier } from './statusTiers';
import type { CatalogEntry } from '../types';

/** Closed badge set. A fourth badge is a design decision, not a code change. */
export const CATALOG_BADGES = ['imported', 'deprecated', 'region_restricted'] as const;

export type CatalogBadge = (typeof CATALOG_BADGES)[number];

/** Tier per badge — the hue axis of the three-axis separation. */
export const CATALOG_BADGE_TIERS = {
  imported: 'success',
  // Warning, not danger: a deprecated entry still works. It is an exception
  // recorded honestly, which is exactly what the warning tier means.
  deprecated: 'warning',
  // Neutral, not warning: the entry is real, browsable and openable. A warning
  // hue would read as "something is wrong with this", and a dimmed or disabled
  // treatment would be a straight lie.
  region_restricted: 'neutral',
} as const satisfies Record<CatalogBadge, StatusTier>;

/** The state string that produces each badge, for the record. */
export const CATALOG_BADGE_SOURCES: Record<CatalogBadge, string> = {
  imported: 'server-provided tenant import record',
  deprecated: "publicationState === 'deprecated'",
  region_restricted: "availabilityState === 'region_blocked'",
};

/**
 * Which badges an entry carries.
 *
 * Order is fixed rather than incidental so a row's badges do not reorder between
 * renders: imported (what you already did) → deprecated (what you should know) →
 * region restricted (where it can run).
 */
export function catalogBadgesFor(entry: CatalogEntry): CatalogBadge[] {
  const badges: CatalogBadge[] = [];
  if (entry.imported === true) badges.push('imported');
  if (entry.publicationState === 'deprecated') badges.push('deprecated');
  if (entry.availabilityState === 'region_blocked') badges.push('region_restricted');
  return badges;
}

/**
 * Whether an entry gets the de-emphasized row treatment.
 *
 * **Only** deprecated does. Region-restricted entries stay at full opacity and
 * stay clickable; dimming them would tell the user a live entry is broken.
 */
export function isDeEmphasized(entry: CatalogEntry): boolean {
  return entry.publicationState === 'deprecated';
}

/**
 * The two halves of de-emphasis, kept as two different mechanisms on purpose.
 *
 * `decoration` dims — chips, tiles, anything redundant with the text. `text`
 * *quiets* by swapping to the secondary colour token at **full opacity**, because
 * `--color-text-secondary` at 60% measures 2.48 and fails AA outright. One shared
 * wrapper opacity would be simpler and would silently break the row's legibility,
 * which is why the split is expressed here rather than left to each cell.
 */
export function deemphasisClasses(entry: CatalogEntry): { decoration: string; text: string } {
  if (!isDeEmphasized(entry)) return { decoration: '', text: 'text-text' };
  return { decoration: 'opacity-60', text: 'text-text-secondary' };
}

/**
 * Presentation order: deprecated entries rank last, everything else keeps the
 * server's order.
 *
 * A stable partition rather than a sort, so the server's ordering — the sort it
 * reports having applied — survives inside each group. This demotes within the
 * rendered page; ranking across the whole cursor-paginated result set would need
 * the ordering to come from the query, which the server owns along with whether
 * deprecated entries reach browse at all.
 */
export function rankDeprecatedLast<T extends CatalogEntry>(entries: T[]): T[] {
  const kept: T[] = [];
  const demoted: T[] = [];
  for (const entry of entries) (isDeEmphasized(entry) ? demoted : kept).push(entry);
  return demoted.length === 0 ? entries : [...kept, ...demoted];
}
