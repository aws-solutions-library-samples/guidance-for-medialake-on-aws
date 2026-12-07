/**
 * SearchResultsSummary — what the search matched, counted PER KIND.
 *
 * There is deliberately no single number here. The blended resource returns assets and
 * timeline moments in one list, and "47 results" over a mix of the two answers neither
 * "how many videos did I find" nor "how many places do I have to look" — so the API
 * sends no `total` and this component invents none.
 *
 * The two figures it does show are on DIFFERENT SCOPES, and saying which is the whole
 * point:
 *
 * - `counts` is GLOBAL and exact — computed over the full result set after the
 *   authorization filter. `counts.assets` is DISTINCT assets, including assets that
 *   matched only through one of their moments, which is why "12 moments across 5 assets"
 *   is a sentence a user can act on.
 * - `merge` is PAGE-SCOPED. Merging runs over the fetched window, not the corpus, so
 *   printing its numbers next to the global ones unqualified is exactly how "7 moments"
 *   becomes someone's answer to "how many moments matched".
 */

import { clsx } from 'clsx';
import { distinctAssetCount } from '../assetCount';
import { useI18n } from '@/i18n';
import type { SearchCounts, SearchMergeReport } from '../types';

export interface SearchResultsSummaryProps {
  /** Global per-kind counts. Absent while the first page is in flight. */
  counts?: SearchCounts;
  /** The current page's merge report. */
  merge?: SearchMergeReport;
  /**
   * Rows actually on the page, for the fallback below.
   *
   * Page-scoped and only read when the per-kind counts cannot be trusted, so it is not a
   * second opinion competing with them.
   */
  rowCount?: number;
  /** The search failed: render nothing rather than a pending "Searching…". */
  failed?: boolean;
  className?: string;
}

export function SearchResultsSummary({
  counts,
  merge,
  rowCount,
  failed = false,
  className,
}: SearchResultsSummaryProps) {
  const { t } = useI18n(['search']);

  const byKind = counts?.byDocumentKind ?? {};
  const hasCounts = counts != null;

  /**
   * Assets falls back to the ``asset`` BUCKET, because there is no top-level total.
   *
   * The API deliberately does not send one: a distinct-asset figure cannot be summed
   * across channels (an asset matching in both the asset and segment lanes would be
   * counted twice) and a cross-index cardinality union is not expressible in one
   * aggregation, so it reports ``assetsByChannel`` instead. Reading only ``counts.assets``
   * therefore printed "0 assets" on EVERY blended search, including a purely lexical one
   * that had a perfectly good bucket — the number was absent, not zero.
   *
   * The bucket is the honest substitute for this one kind: an ``asset`` document IS an
   * asset, so its doc count needs no de-duplication.
   */
  // The same figure the Assets section shows — including assets that matched only through a
  // moment. See `distinctAssetCount`.
  const assets = distinctAssetCount(counts, rowCount ?? 0);
  /**
   * Segments falls back to its bucket for the same reason, and safely.
   *
   * ``segments`` is optional on :type:`SearchCounts` exactly as ``assets`` is, so reading it
   * alone printed "0 moments" whenever the field was absent rather than zero — the failure
   * the ``assets`` fallback above exists to prevent, left unguarded on the sibling field.
   *
   * The substitute is EQUIVALENT, not approximate: the server computes ``segments`` as the
   * sum over ``MOMENT_KINDS``, and ``MOMENT_KINDS`` is ``frozenset(("segment",))`` — a sum
   * over the single ``segment`` bucket. So the bucket is the same number by construction,
   * not a near-enough stand-in.
   */
  const segments = counts?.segments ?? byKind.segment ?? 0;

  /**
   * Whether the buckets account for the result set they are describing.
   *
   * A vector channel returns ranked neighbours, not aggregation buckets — there is no
   * corpus-scoped "number of clips that match", because every vector matches to some
   * degree and the retrieved top-k IS the answer. It still contributes rows and
   * ``matchedDocuments``, so on a semantic search the buckets cover a fraction of the
   * result set, or none of it.
   *
   * TWO independent tests, because either alone leaves a hole:
   *
   * - `matched > bucketed` catches the corpus-scoped shortfall. Trustworthy when
   *   `matchedDocuments` is populated.
   * - `rowCount > bucketed` catches it from the side the USER can see, and is the one that
   *   cannot be defeated. `matchedDocuments` is itself summed only from channels that
   *   reported it, so a response where it is absent or zero collapsed the first test and
   *   resurrected "0 assets · 0 moments" over a full page — which is exactly what was
   *   still being reported after the first fix. Buckets are corpus-scoped and rows are
   *   page-scoped, so in a healthy response `bucketed >= rowCount` always; `bucketed`
   *   below the row count therefore means the buckets demonstrably do not cover the page.
   *
   * A genuinely empty result set fails both (`0 > 0`) and keeps the per-kind line, which
   * is the case where naming both kinds at zero is exactly the informative thing.
   */
  const matched = counts?.matchedDocuments ?? 0;
  const rows = rowCount ?? 0;
  const bucketed = Object.values(byKind).reduce((sum, count) => sum + count, 0);
  const countsIncomplete = hasCounts && (matched > bucketed || rows > bucketed);

  /**
   * What the merge removed, or nothing.
   *
   * `contributors > moments` is the honest test for "the merge collapsed something": when
   * every moment has exactly one contributor nothing merged, and `applied` alone is true
   * even on a page of pure assets. It also subsumes `contributors > 0`.
   *
   * These read the WIRE names. They previously read `momentsOnPage`/`contributorsOnPage`,
   * which the server has never sent, so this line was gated on `undefined > 0` and never
   * rendered — see `SearchMergeReport`.
   */
  const moments = merge?.applied ? (merge.moments ?? 0) : 0;
  const contributors = merge?.applied ? (merge.contributors ?? 0) : 0;
  const mergeCollapsedSomething = moments > 0 && contributors > moments;

  // Nothing is pending once the request has failed; the error panel says what happened.
  if (failed) return null;

  return (
    /*
      Counts and the merge note sit on ONE line.

      They are two halves of one statement — how much was found, and what shaping was
      applied to get there — and stacking them read as two separate announcements, with
      the second looking like a warning about the first. `items-baseline` so the two type
      sizes sit on a common baseline rather than centring against each other, and
      `flex-wrap` so a long merge clause drops to its own line on a narrow viewport
      instead of overflowing the header.

      Both keep their own `data-testid` on inner spans: they are still independently
      present or absent (the merge half only renders when something actually collapsed),
      so a test asserting one must not be able to match the other's text.
    */
    <div className={clsx('flex flex-wrap items-baseline gap-x-2 gap-y-0.5', className)}>
      <p className="text-sm text-text-secondary" data-testid="search-counts">
        {!hasCounts
          ? t('COUNTS.PENDING')
          : countsIncomplete
            ? // One page-scoped number, because it is the only true thing available. Not a
              // retreat from the per-kind design below — that design assumes the
              // aggregations cover the result set.
              t('COUNTS.RESULTS', { count: rows })
            : // Both kinds always named, including at zero: "5 assets · 0 moments" tells the
              // user their query found no moments, where omitting the half that is empty
              // reads as if moments were never searched.
              `${t('COUNTS.ASSETS', { count: assets })} · ${t('COUNTS.MOMENTS', { count: segments })}`}
      </p>

      {/* Scope is `resultSet`, so the copy says "these results" and not "this page".
          Merging runs over the whole retrieved set before pagination — on a 9-row page it
          legitimately reports 130 contributors, and calling that "this page" would be a
          plainly false statement about numbers the user can see. */}
      {mergeCollapsedSomething && (
        <p className="text-xs text-text-tertiary" data-testid="search-merge-note">
          {/* A separator element rather than a leading character in the translated
              string: the copy is reused where it stands alone, and baking "— " into it
              would strand the dash there. `aria-hidden` because a screen reader gets the
              two clauses as separate nodes already and would otherwise read the glyph. */}
          <span aria-hidden="true" className="mr-2 select-none">
            —
          </span>
          {t('COUNTS.MERGED_SEGMENTS', {
            count: moments,
            segments: contributors,
          })}
        </p>
      )}
    </div>
  );
}
