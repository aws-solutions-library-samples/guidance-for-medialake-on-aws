/**
 * Rendering one edge date part at the precision the payload actually stated.
 *
 * ## Why this is its own module
 *
 * The logic was private to `relationships/RelationshipChrome.tsx`, until
 * a second consumer needed it (the Graph Modal's List rendering, whose AC names the
 * "relationship-table grammar" explicitly). Neither existing model could host it:
 * `relationships/relationshipSectionModel.ts` and `support/supportSectionModel.ts`
 * both state in their own docstrings that they must NOT import `formatDate` or
 * `@/i18n`, because `groupCounts.ts` consumes them and a pure count module stops
 * being pure the moment the i18n singleton arrives. Copying the expression into a
 * second component was the other option, and a duplicated timezone guard is how the
 * bug below comes back in one place and not the other.
 *
 * So: a `.ts` module that owns exactly this, imports `formatDate`, and is imported
 * by both renderers. `.ts` rather than `.tsx` so a module of non-component exports
 * cannot spend the zero-headroom `react-refresh` warning budget.
 *
 * ## The two shifts being guarded — both of which shipped
 *
 * - **a bare YEAR.** `formatDate('2024')` parses it as midnight UTC and formats it
 *   locally, so `creditRange: "2024–2025"` came out as "Dec 31, 2023–Dec 31, 2024"
 *   in every negative-offset timezone — a day the payload never carried, in the
 *   wrong year. A year renders verbatim.
 * - **a DATE-ONLY value.** The same bug one precision up, and it reached a
 *   deployment: `'2024-05-01'` is `new Date(...)` at midnight **UTC** formatted
 *   **locally**, so it rendered "Apr 30, 2024" west of Greenwich.
 *   `localCalendarDate` rebuilds the stated Y/M/D at local midnight.
 *
 * A value that is neither — a full datetime — names an INSTANT, so its local
 * calendar date is a fact about the reader's zone and it falls through unchanged.
 */

import { formatDate } from '@/shared/utils';
import { isYearOnlyPart } from './relationships/relationshipSectionModel';
import { localCalendarDate } from './support/supportSectionModel';

/** One date part, formatted at the precision the payload stated. */
export function edgeDateText(part: string | null | undefined): string {
  if (part === null || part === undefined) return '';
  if (isYearOnlyPart(part)) return part;
  return formatDate(localCalendarDate(part) ?? part) || part;
}
