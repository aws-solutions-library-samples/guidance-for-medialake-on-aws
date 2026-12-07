/**
 * Tests for the identity-review logic.
 *
 * These are the rules the API also enforces, so the point of testing them here is that a
 * form which let an under-specified decision through would turn a clear 400 into a submit
 * button that appears to do nothing. Each test names the confusion the rule prevents.
 */

import { describe, expect, it } from 'vitest';

import {
  allowedDecisionKinds,
  bestOccurrence,
  decisionBlocker,
  isIdentityReview,
  mergePayload,
  namingPayload,
  pruneDecision,
  rankMatches,
  seekTargetMs,
  verbForKind,
} from './identity-logic';
import type { IdentityDecision, Review, SubjectOccurrence } from '../types/review';

function occurrence(overrides: Partial<SubjectOccurrence> = {}): SubjectOccurrence {
  return {
    occurrenceId: 'occ-1',
    anchor: { kind: 'TIME_RANGE', timeStartMs: 1_000, timeEndMs: 5_000 },
    ...overrides,
  };
}

describe('isIdentityReview', () => {
  it('recognises both identity purposes', () => {
    expect(isIdentityReview({ purpose: 'identity.naming' })).toBe(true);
    expect(isIdentityReview({ purpose: 'identity.merge' })).toBe(true);
  });

  it('treats an absent purpose as generic', () => {
    // Every review created before the contract is in this state, and it must render exactly
    // as it always did rather than through a panel expecting a payload it has not got.
    expect(isIdentityReview({ purpose: null })).toBe(false);
    expect(isIdentityReview({})).toBe(false);
  });

  it('does not admit an unknown identity-prefixed purpose', () => {
    // A `startsWith('identity.')` test would render a future purpose through panels and a
    // decision form nobody built for it.
    expect(isIdentityReview({ purpose: 'identity.something' as never })).toBe(false);
  });
});

describe('payload accessors', () => {
  it('returns the naming payload only for a naming review', () => {
    const review = {
      purpose: 'identity.naming',
      identityNaming: { schemaVersion: 1 },
    } as unknown as Review;
    expect(namingPayload(review)).toEqual({ schemaVersion: 1 });
    expect(mergePayload(review)).toBeNull();
  });

  it('does not hand back a payload that disagrees with the purpose', () => {
    // Defensive: the API validates this pairing, so a mismatch means something upstream is
    // wrong and rendering the stray payload would hide it.
    const review = {
      purpose: 'identity.merge',
      identityNaming: { schemaVersion: 1 },
    } as unknown as Review;
    expect(namingPayload(review)).toBeNull();
  });
});

describe('allowedDecisionKinds', () => {
  it('offers naming and keep-distinct on a naming review, not merge', () => {
    // The naming payload carries no second identity, so `merge_into` would be a decision the
    // API refuses for lack of a target.
    expect(allowedDecisionKinds('identity.naming')).toEqual(['name', 'reject_not_person', 'defer']);
  });

  it('offers merge and keep-distinct on a merge review, not naming', () => {
    expect(allowedDecisionKinds('identity.merge')).toEqual([
      'merge_into',
      'reject_not_person',
      'defer',
    ]);
  });

  it('offers defer on both, because "I cannot tell yet" is always an answer', () => {
    expect(allowedDecisionKinds('identity.naming')).toContain('defer');
    expect(allowedDecisionKinds('identity.merge')).toContain('defer');
  });

  it('offers nothing on a generic review', () => {
    expect(allowedDecisionKinds('generic')).toEqual([]);
    expect(allowedDecisionKinds(null)).toEqual([]);
  });
});

describe('decisionBlocker', () => {
  it('accepts naming an existing identity', () => {
    expect(decisionBlocker({ kind: 'name', target: { entityId: 'e-1' } })).toBeNull();
  });

  it('accepts naming a new identity with a kind', () => {
    expect(
      decisionBlocker({ kind: 'name', target: { name: 'Jane Doe', identityKind: 'human_person' } })
    ).toBeNull();
  });

  it('refuses naming both an existing and a new identity', () => {
    // Ambiguous about whether to create a person.
    expect(decisionBlocker({ kind: 'name', target: { entityId: 'e-1', name: 'Jane Doe' } })).toBe(
      'IDENTITY.DECISION.ERROR_TARGET_BOTH'
    );
  });

  it('refuses naming neither', () => {
    expect(decisionBlocker({ kind: 'name', target: {} })).toBe(
      'IDENTITY.DECISION.ERROR_TARGET_MISSING'
    );
    expect(decisionBlocker({ kind: 'name' })).toBe('IDENTITY.DECISION.ERROR_TARGET_MISSING');
  });

  it('refuses a new identity with no kind', () => {
    // `identityKind` is what makes a person distinguishable from a character they portray,
    // and it cannot be inferred from a name.
    expect(decisionBlocker({ kind: 'name', target: { name: 'Jane Doe' } })).toBe(
      'IDENTITY.DECISION.ERROR_KIND_MISSING'
    );
  });

  it('refuses a merge with no target', () => {
    expect(decisionBlocker({ kind: 'merge_into' })).toBe(
      'IDENTITY.DECISION.ERROR_MERGE_TARGET_MISSING'
    );
    expect(decisionBlocker({ kind: 'merge_into', mergeTargetEntityId: 'e-2' })).toBeNull();
  });

  it('requires nothing of a keep-distinct decision, matching the API', () => {
    // Two different outcomes share this kind. On a MERGE review it means "these two are
    // different people" and the server derives the pair from the review itself; on a
    // NAMING review it means "that is not a person" — a poster, a reflection — which has
    // no second party at all. Demanding an entity id here made the poster case
    // impossible to record.
    expect(decisionBlocker({ kind: 'reject_not_person' })).toBeNull();
    expect(
      decisionBlocker({
        kind: 'reject_not_person',
        negativeConstraint: { entityA: 'e-1', entityB: 'e-2' },
      })
    ).toBeNull();
  });

  it('refuses a deferral with no reason', () => {
    // A deferral leaves the review open for somebody else; an unexplained one leaves them
    // with no idea what to resolve.
    expect(decisionBlocker({ kind: 'defer', defer: {} })).toBe(
      'IDENTITY.DECISION.ERROR_DEFER_REASON_MISSING'
    );
    expect(decisionBlocker({ kind: 'defer', defer: { reason: 'Need a better frame' } })).toBeNull();
  });

  it('refuses an unknown kind', () => {
    expect(decisionBlocker({ kind: 'teleport' as never })).toBe(
      'IDENTITY.DECISION.ERROR_KIND_UNKNOWN'
    );
  });
});

describe('pruneDecision', () => {
  it('keeps only the fields the chosen kind owns', () => {
    // A reviewer who tried naming, changed to merge, and submitted would otherwise send a
    // `target` the API refuses as misplaced — for a reason they cannot see in the form.
    const messy: IdentityDecision = {
      kind: 'merge_into',
      mergeTargetEntityId: 'e-2',
      target: { name: 'Jane Doe' },
      negativeConstraint: { entityA: 'e-3', entityB: 'e-4' },
      defer: { reason: 'later' },
    };
    expect(pruneDecision(messy)).toEqual({ kind: 'merge_into', mergeTargetEntityId: 'e-2' });
  });

  it('keeps a trimmed rationale and drops an empty one', () => {
    expect(pruneDecision({ kind: 'defer', defer: { reason: 'x' }, rationale: '  why  ' })).toEqual({
      kind: 'defer',
      defer: { reason: 'x' },
      rationale: 'why',
    });
    expect(
      pruneDecision({ kind: 'defer', defer: { reason: 'x' }, rationale: '   ' })
    ).not.toHaveProperty('rationale');
  });
});

describe('verbForKind', () => {
  it('maps a deferral to the only non-terminal verb', () => {
    // A deferral must NOT finalize the review. Mapping it to approve would close a review
    // nobody has actually answered.
    expect(verbForKind('defer')).toBe('request_changes');
  });

  it('maps a keep-distinct outcome to reject', () => {
    expect(verbForKind('reject_not_person')).toBe('reject');
  });

  it('maps a resolution to approve', () => {
    expect(verbForKind('name')).toBe('approve');
    expect(verbForKind('merge_into')).toBe('approve');
  });
});

describe('bestOccurrence', () => {
  it('picks the best quality rank, which is the lowest number', () => {
    // Rank 1 is the frontal, well-lit frame the quality ranking put first. Showing an arbitrary
    // occurrence would ask somebody to identify a person from a profile shot.
    const best = bestOccurrence([
      occurrence({ occurrenceId: 'worse', qualityRank: 5 }),
      occurrence({ occurrenceId: 'better', qualityRank: 1 }),
    ]);
    expect(best?.occurrenceId).toBe('better');
  });

  it('treats an unranked occurrence as worst rather than best', () => {
    const best = bestOccurrence([
      occurrence({ occurrenceId: 'unranked' }),
      occurrence({ occurrenceId: 'ranked', qualityRank: 9 }),
    ]);
    expect(best?.occurrenceId).toBe('ranked');
  });

  it('returns null for an empty set', () => {
    expect(bestOccurrence([])).toBeNull();
  });

  it('does not mutate the input order', () => {
    const list = [
      occurrence({ occurrenceId: 'a', qualityRank: 5 }),
      occurrence({ occurrenceId: 'b', qualityRank: 1 }),
    ];
    bestOccurrence(list);
    expect(list.map((o) => o.occurrenceId)).toEqual(['a', 'b']);
  });
});

describe('seekTargetMs', () => {
  it('prefers a region frame time over the track start', () => {
    // The region IS the evidence frame. Seeking to the track start would show the moment the
    // person entered rather than the moment the crop was taken.
    expect(
      seekTargetMs(
        occurrence({ anchor: { kind: 'REGION', timeStartMs: 1_000, frameTimeMs: 4_200 } })
      )
    ).toBe(4_200);
  });

  it('falls back to the track start', () => {
    expect(seekTargetMs(occurrence())).toBe(1_000);
  });

  it('returns null when the occurrence has no time at all', () => {
    // A still image's occurrence. There is nothing to seek, and seeking to 0 would look like
    // a deliberate jump.
    expect(seekTargetMs(occurrence({ anchor: { kind: 'REGION' } }))).toBeNull();
  });

  it('treats an explicit zero as a real time, not as absent', () => {
    expect(seekTargetMs(occurrence({ anchor: { kind: 'REGION', frameTimeMs: 0 } }))).toBe(0);
  });
});

describe('rankMatches', () => {
  it('sorts by similarity descending', () => {
    const ranked = rankMatches([
      { entityId: 'low', similarity: 80 },
      { entityId: 'high', similarity: 99 },
    ]);
    expect(ranked.map((m) => m.entityId)).toEqual(['high', 'low']);
  });

  it('keeps suppressed matches but sorts them last', () => {
    // Omitting them leaves a reviewer wondering why an obvious match is missing — and liable
    // to recreate a pairing somebody already rejected.
    const ranked = rankMatches([
      { entityId: 'suppressed', similarity: 99, suppressed: true },
      { entityId: 'live', similarity: 86 },
    ]);
    expect(ranked.map((m) => m.entityId)).toEqual(['live', 'suppressed']);
  });

  it('does not mutate the input', () => {
    const list = [
      { entityId: 'a', similarity: 80 },
      { entityId: 'b', similarity: 99 },
    ];
    rankMatches(list);
    expect(list.map((m) => m.entityId)).toEqual(['a', 'b']);
  });
});
