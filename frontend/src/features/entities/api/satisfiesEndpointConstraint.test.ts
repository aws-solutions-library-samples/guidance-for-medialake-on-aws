/**
 * Tests for `satisfiesEndpointConstraint` — the client-side mirror of the
 * server's kind-aware endpoint check.
 *
 * The server remains the authority and still returns 422; this only keeps the
 * link picker from offering a choice that cannot succeed. So the cases that
 * matter are the ones where client and server must AGREE — above all that an
 * unset discriminator fails rather than passes.
 *
 * No SEEDED contract narrows by kind since `portrays` was retired (a character is its own type, so a type-level pair says what the
 * kind constraint used to). A tenant may still author one, so the mechanism is exercised
 * with such a contract: an identified human flags a recurring face nobody has named.
 */

import { describe, expect, it } from 'vitest';
import { satisfiesEndpointConstraint, type RelationshipTypeOption } from './index';

function relationshipType(
  endpointConstraints: RelationshipTypeOption['endpointConstraints']
): RelationshipTypeOption {
  return {
    id: 'flagged-for',
    displayName: 'Flagged for',
    reverseLabel: 'flags',
    sourceTypes: ['person'],
    targetTypes: ['person'],
    cardinality: 'many_to_many',
    allowCircular: false,
    endpointConstraints,
    origin: 'tenant',
  };
}

const FLAGGED_FOR = relationshipType({
  source: { entityTypeId: 'person', fields: { identityKind: ['human_person'] } },
  target: { entityTypeId: 'person', fields: { identityKind: ['unknown_recurring_identity'] } },
});

describe('satisfiesEndpointConstraint', () => {
  it('accepts a human person as the constrained source', () => {
    expect(
      satisfiesEndpointConstraint(FLAGGED_FOR, 'source', { identityKind: 'human_person' })
    ).toBe(true);
  });

  it('rejects an unknown recurring identity as the constrained source', () => {
    expect(
      satisfiesEndpointConstraint(FLAGGED_FOR, 'source', {
        identityKind: 'unknown_recurring_identity',
      })
    ).toBe(false);
  });

  it('accepts an unknown recurring identity as the constrained target', () => {
    expect(
      satisfiesEndpointConstraint(FLAGGED_FOR, 'target', {
        identityKind: 'unknown_recurring_identity',
      })
    ).toBe(true);
  });

  it('rejects a human person as the target, although the TYPE is admitted', () => {
    // The whole reason the mechanism exists: `targetTypes` is `['person']`, and a
    // human person is a person.
    expect(
      satisfiesEndpointConstraint(FLAGGED_FOR, 'target', { identityKind: 'human_person' })
    ).toBe(false);
  });

  it('rejects an entity with no identity kind', () => {
    // Must match the server, which treats an absent value as a non-member. An
    // identity whose kind was never established satisfies no kind constraint.
    expect(satisfiesEndpointConstraint(FLAGGED_FOR, 'source', {})).toBe(false);
    expect(satisfiesEndpointConstraint(FLAGGED_FOR, 'target', {})).toBe(false);
  });

  it('accepts any kind when the contract constrains nothing', () => {
    // sameAs is kind-agnostic by design — merge lineage collapses an unknown onto
    // a named human, which a kind constraint would refuse.
    const sameAs = relationshipType({});
    for (const endpoint of ['source', 'target'] as const) {
      expect(satisfiesEndpointConstraint(sameAs, endpoint, {})).toBe(true);
      expect(
        satisfiesEndpointConstraint(sameAs, endpoint, {
          identityKind: 'unknown_recurring_identity',
        })
      ).toBe(true);
    }
  });

  it('accepts anything on the endpoint that is not constrained', () => {
    const sourceOnly = relationshipType({
      source: { fields: { identityKind: ['human_person'] } },
    });
    expect(satisfiesEndpointConstraint(sourceOnly, 'target', {})).toBe(true);
  });

  it('treats an empty allowed list as no constraint rather than as unsatisfiable', () => {
    // The server refuses to PUBLISH an empty list, so this shape should never
    // arrive. If it does, offering the candidate and letting the server rule is
    // better than an empty picker with no explanation.
    const empty = relationshipType({ source: { fields: { identityKind: [] } } });
    expect(satisfiesEndpointConstraint(empty, 'source', {})).toBe(true);
  });

  it('ignores a constraint on a field the client cannot see', () => {
    // Only `identityKind` rides the list response. A constraint on anything else
    // is left to the server — the candidate is offered and the submit may 422,
    // which is the honest behaviour for a check the client cannot perform.
    const other = relationshipType({ source: { fields: { franchise: ['example'] } } });
    expect(satisfiesEndpointConstraint(other, 'source', { identityKind: 'human_person' })).toBe(
      true
    );
  });
});
