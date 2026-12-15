/**
 * Minimum-similarity gating.
 *
 * The fixture similarities are measured on nab24 (Marengo 3.0, (1 + cosine) / 2): the
 * right clip for a matching query 0.58, other clips 0.52-0.54, nonsense 0.49-0.52.
 */

import { describe, expect, it } from 'vitest';
import {
  DEFAULT_RELEVANCE,
  RELEVANCE_SHOW_ALL,
  SIMILARITY_MAX,
  SIMILARITY_MIN,
  gateByRelevance,
  isRelevanceGateActive,
  shouldFetchMore,
  similarityOf,
} from '../relevance';

const row = (id: string, score?: number | null) => ({
  id,
  semanticMoment: score === undefined ? undefined : { score },
});

const MATCHING = [row('match', 0.58), row('other-a', 0.54), row('other-b', 0.52)];
const NONSENSE = [row('n1', 0.515), row('n2', 0.512), row('n3', 0.51)];

describe('the scale', () => {
  it('has a default inside the slider range and above the nonsense scores', () => {
    expect(DEFAULT_RELEVANCE).toBeGreaterThan(SIMILARITY_MIN);
    expect(DEFAULT_RELEVANCE).toBeLessThan(SIMILARITY_MAX);
    expect(DEFAULT_RELEVANCE).toBeGreaterThan(0.54);
    expect(DEFAULT_RELEVANCE).toBeLessThan(0.58);
  });

  it('turns gating off at the low end of the slider', () => {
    expect(RELEVANCE_SHOW_ALL).toBe(SIMILARITY_MIN);
  });
});

describe('reading the similarity', () => {
  it('reads the raw score of the vector lane', () => {
    expect(similarityOf(row('a', 0.58))).toBe(0.58);
  });

  it('reports none for a keyword-only row or a bad number', () => {
    expect(similarityOf(row('a'))).toBeNull();
    expect(similarityOf(row('a', null))).toBeNull();
    expect(similarityOf(row('a', Number.NaN))).toBeNull();
  });
});

describe('gating the list', () => {
  it('keeps only the close match at the default', () => {
    const { items, hidden, applied } = gateByRelevance(MATCHING, DEFAULT_RELEVANCE);

    expect(applied).toBe(true);
    expect(items.map((r) => r.id)).toEqual(['match']);
    expect(hidden).toBe(2);
  });

  it('returns nothing for a nonsense query at the default', () => {
    const { items, hidden } = gateByRelevance(NONSENSE, DEFAULT_RELEVANCE);

    expect(items).toHaveLength(0);
    expect(hidden).toBe(3);
  });

  it('removes more rows as the minimum rises', () => {
    const counts = [0.5, 0.53, 0.56, 0.6].map((min) => gateByRelevance(MATCHING, min).items.length);

    expect(counts).toEqual([3, 2, 1, 0]);
  });

  it('keeps a row exactly at the minimum', () => {
    expect(gateByRelevance([row('edge', 0.55)], 0.55).items).toHaveLength(1);
  });

  it('gates nothing at the show-all position and says it did not run', () => {
    const { items, hidden, applied } = gateByRelevance(NONSENSE, RELEVANCE_SHOW_ALL);

    expect(items).toHaveLength(3);
    expect(hidden).toBe(0);
    expect(applied).toBe(false);
  });

  it('refuses to gate a list that is not relevance-ordered', () => {
    const { items, applied } = gateByRelevance(NONSENSE, 0.7, { ordered: false });

    expect(items).toHaveLength(3);
    expect(applied).toBe(false);
  });

  it('keeps keyword-only rows, which have no similarity', () => {
    const mixed = [row('keyword'), row('weak', 0.5), row('strong', 0.6)];

    expect(gateByRelevance(mixed, 0.55).items.map((r) => r.id)).toEqual(['keyword', 'strong']);
  });

  it('does not depend on row order', () => {
    const weakFirst = [row('weak', 0.5), row('strong', 0.6)];

    expect(gateByRelevance(weakFirst, 0.55).items.map((r) => r.id)).toEqual(['strong']);
  });
});

describe('paging', () => {
  it('follows the API, because a weak row says nothing about later pages', () => {
    expect(shouldFetchMore(true)).toBe(true);
    expect(shouldFetchMore(false)).toBe(false);
  });
});

describe('when a threshold may be applied at all', () => {
  it('needs a relevance ordering AND semantic to have applied', () => {
    expect(isRelevanceGateActive({ relevanceOrdered: true, semanticApplied: true })).toBe(true);
  });

  it('stands down on a keyword search even under a relevance sort', () => {
    expect(isRelevanceGateActive({ relevanceOrdered: true, semanticApplied: false })).toBe(false);
  });

  it('stands down under a non-relevance sort', () => {
    expect(isRelevanceGateActive({ relevanceOrdered: false, semanticApplied: true })).toBe(false);
  });
});
