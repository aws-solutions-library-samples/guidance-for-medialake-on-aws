/**
 * The counts line must not state a figure it does not have.
 *
 * This file exists because of what a semantic search rendered live: the heading
 * "0 assets · 0 moments" directly above nine visible result cards. Zero is a definite
 * answer, so the line was not merely unhelpful — it contradicted the page.
 *
 * The cause is structural, not a typo. Per-kind counts come from OpenSearch aggregation
 * buckets, and a vector channel returns ranked neighbours instead: there is no
 * corpus-scoped "number of clips that match", because every vector matches to some degree
 * and the retrieved top-k IS the answer. So on the semantic path `byDocumentKind` arrives
 * empty while `matchedDocuments` is populated, and the component has to tell that state
 * apart from a genuinely empty result set.
 */

import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    // Interpolates, because what these tests pin IS the count that reaches the string.
    t: (key: string, vars?: Record<string, unknown>) =>
      vars && 'count' in vars ? `${key}:${String(vars.count)}` : key,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

import { SearchResultsSummary } from '../components/SearchResultsSummary';

const line = () => screen.getByTestId('search-counts').textContent;

describe('the per-kind counts line', () => {
  it('falls back to a page-scoped result count when the aggregations are absent', () => {
    // THE REGRESSION: this shape is exactly what a semantic search returns.
    render(
      <SearchResultsSummary
        counts={{ byDocumentKind: {}, segments: 0, matchedDocuments: 130 }}
        rowCount={9}
      />
    );

    expect(line()).toBe('COUNTS.RESULTS:9');
  });

  it('still names both kinds at zero for a genuinely empty result set', () => {
    // `matchedDocuments: 0` is the discriminator. Here zero IS the answer, and saying
    // "0 moments" tells the user moments were searched and found nothing — which is
    // different from not mentioning them.
    render(
      <SearchResultsSummary
        counts={{ byDocumentKind: {}, assets: 0, segments: 0, matchedDocuments: 0 }}
        rowCount={0}
      />
    );

    expect(line()).toBe('COUNTS.ASSETS:0 · COUNTS.MOMENTS:0');
  });

  it('prefers real per-kind counts whenever it has them', () => {
    render(
      <SearchResultsSummary
        counts={{
          byDocumentKind: { asset: 5, segment: 12 },
          assets: 5,
          segments: 12,
          matchedDocuments: 17,
        }}
        rowCount={17}
      />
    );

    expect(line()).toBe('COUNTS.ASSETS:5 · COUNTS.MOMENTS:12');
  });

  it('reports the asset bucket when the response sends no top-level assets total', () => {
    // The OLDER bug, present on every blended search: the API deliberately omits a
    // single `assets` total (it cannot be summed across channels) and sends
    // `assetsByChannel` instead, so reading only `counts.assets` printed "0 assets" over
    // a perfectly good bucket. Buckets sum to the total here, so the per-kind line is
    // right — it just has to read the bucket.
    render(
      <SearchResultsSummary
        counts={{ byDocumentKind: { asset: 1 }, segments: 0, matchedDocuments: 1 }}
        rowCount={1}
      />
    );

    expect(line()).toBe('COUNTS.ASSETS:1 · COUNTS.MOMENTS:0');
  });

  it('falls back when the buckets cover only SOME of the matched documents', () => {
    // A hybrid search: the lexical asset channel aggregated, the vector channels did not.
    // "1 asset · 0 moments" above ten cards is a true sentence that reads as a false one,
    // so the incomplete-bucket test has to catch the partial case and not just the empty
    // one.
    render(
      <SearchResultsSummary
        counts={{ byDocumentKind: { asset: 1 }, segments: 0, matchedDocuments: 130 }}
        rowCount={10}
      />
    );

    expect(line()).toBe('COUNTS.RESULTS:10');
  });

  it('falls back even when matchedDocuments is absent', () => {
    // THE HOLE IN THE FIRST FIX, and what was still being reported: `matchedDocuments` is
    // itself summed only from channels that report it, so a response that omits it
    // collapsed the `matched > bucketed` test and the per-kind line came back — "0 assets
    // · 0 moments" over a full page again. The row count is the test that cannot be
    // defeated, because it is the same thing the user is looking at.
    render(<SearchResultsSummary counts={{ byDocumentKind: {}, segments: 0 }} rowCount={9} />);

    expect(line()).toBe('COUNTS.RESULTS:9');
  });

  it('falls back when matchedDocuments is zero but rows came back anyway', () => {
    render(
      <SearchResultsSummary
        counts={{ byDocumentKind: {}, segments: 0, matchedDocuments: 0 }}
        rowCount={9}
      />
    );

    expect(line()).toBe('COUNTS.RESULTS:9');
  });

  it('says it is still searching when no counts have arrived at all', () => {
    render(<SearchResultsSummary rowCount={0} />);
    expect(line()).toBe('COUNTS.PENDING');
  });
});

/**
 * The merge note had never rendered once in production.
 *
 * `SearchMergeReport` declared `momentsOnPage`, `contributorsOnPage` and `mergedRowsOnPage`;
 * the server has always sent `moments`, `contributors` and `rowsRemoved`. Every read was
 * `undefined`, the note was gated on `undefined > 0`, and the fixtures used the invented
 * names — so the type, the tests and the stories all agreed with each other and disagreed
 * with the wire. These tests use the wire shape, which is the only thing that can catch it.
 */
describe('the merge note', () => {
  const note = () => screen.queryByTestId('search-merge-note');

  it('reports what the merge collapsed, using the wire field names', () => {
    render(
      <SearchResultsSummary
        counts={{ byDocumentKind: {}, segments: 0, matchedDocuments: 130 }}
        merge={{
          applied: true,
          scope: 'resultSet',
          moments: 67,
          contributors: 130,
          rowsRemoved: 63,
        }}
        rowCount={9}
      />
    );

    expect(note()).toHaveTextContent('COUNTS.MERGED_SEGMENTS:67');
  });

  it('stays silent when nothing actually collapsed', () => {
    // One contributor per moment means no merging happened. `applied: true` alone is not
    // evidence of a collapse — it is true on a page of pure assets.
    render(
      <SearchResultsSummary
        counts={{ byDocumentKind: { asset: 5 }, segments: 0, matchedDocuments: 5 }}
        merge={{ applied: true, scope: 'resultSet', moments: 5, contributors: 5, rowsRemoved: 0 }}
        rowCount={5}
      />
    );

    expect(note()).not.toBeInTheDocument();
  });

  it('stays silent when merging was switched off', () => {
    render(
      <SearchResultsSummary
        counts={{ byDocumentKind: { asset: 5 }, segments: 0, matchedDocuments: 5 }}
        merge={{ applied: false, scope: 'resultSet' }}
        rowCount={5}
      />
    );

    expect(note()).not.toBeInTheDocument();
  });
});

describe('the counts and the merge note share one line', () => {
  /** Both halves rendered, so there is something to arrange. */
  function renderBoth() {
    return render(
      <SearchResultsSummary
        counts={{ byDocumentKind: { asset: 8, segment: 25 }, segments: 25, matchedDocuments: 143 }}
        merge={{
          applied: true,
          scope: 'resultSet',
          moments: 118,
          contributors: 143,
          rowsRemoved: 25,
        }}
        rowCount={25}
      />
    );
  }

  it('puts them in one flex row, not a column', () => {
    // Asserted on the container's own classes rather than by measuring geometry, because
    // jsdom computes no layout — an offsetTop comparison here would pass whatever the
    // flex direction was and prove nothing.
    const { container } = renderBoth();
    const wrapper = container.firstElementChild as HTMLElement;

    expect(wrapper.className).toContain('flex-wrap');
    expect(wrapper.className).not.toContain('flex-col');
  });

  it('keeps both halves individually addressable', () => {
    // Merging the two into a single node would have been the easy way to get one line,
    // and would have broken every assertion that distinguishes them — including the ones
    // above that check the merge half is ABSENT when nothing collapsed.
    renderBoth();

    expect(screen.getByTestId('search-counts')).toBeInTheDocument();
    expect(screen.getByTestId('search-merge-note')).toBeInTheDocument();
  });

  it('does not bake the separator into the translated copy', () => {
    // The dash is a layout join, not part of the sentence: the same string is used where
    // it stands alone, and a leading "— " would be stranded there. It is also aria-hidden,
    // so it must not be part of the key's interpolated output.
    renderBoth();

    expect(screen.getByTestId('search-merge-note').textContent).toContain('—');
    expect(
      screen.getByTestId('search-merge-note').querySelector('[aria-hidden="true"]')
    ).not.toBeNull();
  });
});

describe('after the search failed', () => {
  it('renders nothing instead of a pending "Searching…"', () => {
    const { container } = render(<SearchResultsSummary failed />);
    expect(container).toBeEmptyDOMElement();
    expect(screen.queryByTestId('search-counts')).toBeNull();
  });
});
