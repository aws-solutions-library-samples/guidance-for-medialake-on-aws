/**
 * Relevance gating — normalisation stability and the pagination consequence.
 *
 * The fixture scores are real, taken from a a live test deployment response for
 * "news anchor talking": RRF-fused, 0.00893 to 0.03217, monotonically descending. Using
 * the real shape matters because both hazards this module exists to avoid come from it —
 * the scale is not absolute, and the order is what makes gating a prefix.
 */

import { describe, expect, it } from 'vitest';
import {
  DEFAULT_RELEVANCE,
  RELEVANCE_SHOW_ALL,
  gateByRelevance,
  isRelevanceGateActive,
  relevanceCutoff,
  shouldFetchMore,
  topScoreOf,
} from '../relevance';

/** The measured first page, descending, as the API returned it. */
const PAGE = [
  0.03217, 0.03076, 0.0274, 0.02561, 0.0252, 0.0248, 0.02441, 0.02404, 0.02367, 0.02332, 0.02264,
  0.02232, 0.0187, 0.0175, 0.0166, 0.0155, 0.0148, 0.0139, 0.0131, 0.0126, 0.0122, 0.01187, 0.01172,
  0.01116, 0.00987,
].map((score, i) => ({ id: `r${i}`, score }));

describe('the cut-off is relative, not absolute', () => {
  it('scales with the top score of the set', () => {
    // The same slider position must mean "half as good as the best hit" on every query,
    // because an RRF magnitude is a function of channel count and rank depth, not of
    // match quality. A fixed number here would mean something different every search.
    expect(relevanceCutoff(0.5, 0.03217)).toBeCloseTo(0.016085, 6);
    expect(relevanceCutoff(0.5, 0.5)).toBeCloseTo(0.25, 6);
  });

  it('gates nothing at the show-all position', () => {
    expect(relevanceCutoff(RELEVANCE_SHOW_ALL, 0.03217)).toBeNull();
  });

  it('gates nothing when there is no usable top score', () => {
    // A result set with no scores at all (or a nonsensical one) must not be filtered on a
    // number that does not exist.
    expect(relevanceCutoff(0.5, null)).toBeNull();
    expect(relevanceCutoff(0.5, 0)).toBeNull();
    expect(relevanceCutoff(0.5, Number.NaN)).toBeNull();
  });

  it('reads the top score as the first scored row, not a max', () => {
    // Taking a max would silently accept a NON-descending list, which is precisely the
    // case where gating must be refused rather than applied to a middle slice.
    expect(topScoreOf(PAGE)).toBe(0.03217);
    expect(topScoreOf([{ score: null }, { score: 0.02 }, { score: 0.9 }])).toBe(0.02);
    expect(topScoreOf([])).toBeNull();
  });
});

describe('normalisation is stable as pages append', () => {
  it('does not move the cut-off when a weaker page arrives', () => {
    // THE UX HAZARD. Min-max over the loaded set would drop the minimum on every append,
    // moving the cut-off and making rows already on screen vanish under the user. The top
    // score is the head of a descending list, so appending cannot change it.
    const before = relevanceCutoff(0.5, topScoreOf(PAGE));
    const withSecondPage = [
      ...PAGE,
      ...[0.008, 0.007, 0.006].map((s, i) => ({ id: `p2${i}`, score: s })),
    ];
    const after = relevanceCutoff(0.5, topScoreOf(withSecondPage));

    expect(after).toBe(before);
  });

  it('keeps every row it had already shown after an append', () => {
    const first = gateByRelevance(PAGE, 0.5).items.map((r) => r.id);
    const second = gateByRelevance([...PAGE, { id: 'weak', score: 0.001 }], 0.5).items.map(
      (r) => r.id
    );

    expect(second.slice(0, first.length)).toEqual(first);
  });
});

describe('gating the list', () => {
  it('drops the weak tail and reports how much', () => {
    const { items, hidden, applied } = gateByRelevance(PAGE, 0.5);

    expect(applied).toBe(true);
    expect(items.length).toBeLessThan(PAGE.length);
    expect(hidden).toBe(PAGE.length - items.length);
    // Prefix property: everything kept is contiguous from the top.
    expect(items.map((r) => r.id)).toEqual(PAGE.slice(0, items.length).map((r) => r.id));
  });

  it('shows everything at the show-all position and says it did not gate', () => {
    const { items, hidden, applied } = gateByRelevance(PAGE, RELEVANCE_SHOW_ALL);

    expect(items).toHaveLength(PAGE.length);
    expect(hidden).toBe(0);
    // `applied: false` so the caller cannot render "N hidden" over a number that is zero
    // because nothing ran, which reads as "nothing was weak".
    expect(applied).toBe(false);
  });

  it('refuses to gate a list that is not ordered by score', () => {
    // Under a date sort the user asked for "newest first". Answering with "newest first,
    // minus the ones I judged weak, from the middle" is a different question.
    const { items, applied } = gateByRelevance(PAGE, 0.9, { ordered: false });

    expect(items).toHaveLength(PAGE.length);
    expect(applied).toBe(false);
  });

  it('keeps unscored rows rather than treating them as weak', () => {
    // An absent score is not a low score. Hiding these would look like data loss.
    const mixed = [
      { id: 'a', score: 0.03 },
      { id: 'b', score: null },
      { id: 'c', score: 0.001 },
    ];
    const { items } = gateByRelevance(mixed, 0.5);

    expect(items.map((r) => r.id)).toEqual(['a', 'b']);
  });

  it('has a default that keeps the medium band, not just the top few', () => {
    const { items } = gateByRelevance(PAGE, DEFAULT_RELEVANCE);

    // The measured floor/top ratio is 0.28, so a 0.75 default would have cut 25 rows to
    // about 7 — hiding most of the set rather than trimming a weak tail.
    expect(items.length).toBeGreaterThan(PAGE.length / 2);
    expect(items.length).toBeLessThan(PAGE.length);
  });
});

describe('paging interacts with the gate, not around it', () => {
  it('keeps loading forever at the show-all position', () => {
    // The explicit ask: drag to low relevance and it shows everything and keeps going.
    expect(shouldFetchMore(PAGE, RELEVANCE_SHOW_ALL, true)).toBe(true);
  });

  it('stops once the loaded tail has fallen below the cut-off', () => {
    // THE NON-OBVIOUS ONE. The list is descending, so a tail below the cut-off proves
    // every later page is below it too. Fetching more would run the most expensive read in
    // the product to retrieve rows guaranteed to be filtered straight back out — an
    // infinite scroll that never adds a row.
    expect(shouldFetchMore(PAGE, 0.5, true)).toBe(false);
  });

  it('keeps loading while the tail is still above the cut-off', () => {
    // The prefix may continue into the next page, so it must not stop early.
    const strong = [{ score: 0.03 }, { score: 0.029 }, { score: 0.028 }];
    expect(shouldFetchMore(strong, 0.5, true)).toBe(true);
  });

  it('never fetches when the API says there is no more', () => {
    expect(shouldFetchMore(PAGE, RELEVANCE_SHOW_ALL, false)).toBe(false);
    expect(shouldFetchMore(PAGE, 0.5, false)).toBe(false);
  });

  it('keeps loading under a non-relevance sort, where the gate is off', () => {
    expect(shouldFetchMore(PAGE, 0.9, true, { ordered: false })).toBe(true);
  });

  it('keeps loading when there is no usable score to gate on', () => {
    // Refusing to page because scores are missing would strand the list at page one.
    expect(shouldFetchMore([{ score: null }, { score: null }], 0.5, true)).toBe(true);
  });
});

describe('when a relevance threshold may be applied at all', () => {
  it('needs a relevance ordering AND semantic to have applied', () => {
    expect(isRelevanceGateActive({ relevanceOrdered: true, semanticApplied: true })).toBe(true);
  });

  it('stands down on a keyword search even under a relevance sort', () => {
    // Regression. The slider is not rendered for a keyword search, so a `rel` left in the
    // address from an earlier semantic search would otherwise keep filtering rows against
    // BM25 magnitudes with no visible control to undo it.
    expect(isRelevanceGateActive({ relevanceOrdered: true, semanticApplied: false })).toBe(false);
  });

  it('stands down under a non-relevance sort even when semantic applied', () => {
    // A score threshold under a date sort cuts rows out of the middle of the requested order.
    expect(isRelevanceGateActive({ relevanceOrdered: false, semanticApplied: true })).toBe(false);
  });

  it('stands down when neither holds', () => {
    expect(isRelevanceGateActive({ relevanceOrdered: false, semanticApplied: false })).toBe(false);
  });

  it('is the same answer the gate and the paging decision consume', () => {
    // The composed flag is what both callers receive; proving the mechanism honours it here
    // keeps the gate, the hidden-count and the fetch decision from disagreeing.
    const active = isRelevanceGateActive({ relevanceOrdered: true, semanticApplied: false });
    expect(gateByRelevance(PAGE, 0.9, { ordered: active }).applied).toBe(false);
    expect(shouldFetchMore(PAGE, 0.9, true, { ordered: active })).toBe(true);
  });
});
