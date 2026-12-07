/**
 * Tests for `satisfiesEndpointConstraint` — the client-side mirror of the
 * server's kind-aware endpoint check.
 *
 * The server remains the authority and still returns 422; this only keeps the
 * link picker from offering a choice that cannot succeed. So the cases that
 * matter are the ones where client and server must AGREE — above all that an
 * unset discriminator fails rather than passes.
 */

import { describe, expect, it } from 'vitest';
import { satisfiesEndpointConstraint, type RelationshipTypeOption } from './index';

function relationshipType(
  endpointConstraints: RelationshipTypeOption['endpointConstraints']
): RelationshipTypeOption {
  return {
    id: 'portrays',
    displayName: 'Portrays',
    reverseLabel: 'portrayedBy',
    sourceTypes: ['person'],
    targetTypes: ['person'],
    cardinality: 'many_to_many',
    allowCircular: false,
    endpointConstraints,
    origin: 'system',
  };
}

const PORTRAYS = relationshipType({
  source: { entityTypeId: 'person', fields: { identityKind: ['human_person'] } },
  target: {
    entityTypeId: 'person',
    fields: { identityKind: ['fictional_character', 'animated_character'] },
  },
});

describe('satisfiesEndpointConstraint', () => {
  it('accepts a human person as the source of portrays', () => {
    expect(satisfiesEndpointConstraint(PORTRAYS, 'source', { identityKind: 'human_person' })).toBe(
      true
    );
  });

  it('rejects a character as the source of portrays', () => {
    expect(
      satisfiesEndpointConstraint(PORTRAYS, 'source', { identityKind: 'fictional_character' })
    ).toBe(false);
  });

  it('accepts either character kind as the target', () => {
    for (const kind of ['fictional_character', 'animated_character'] as const) {
      expect(satisfiesEndpointConstraint(PORTRAYS, 'target', { identityKind: kind })).toBe(true);
    }
  });

  it('rejects a human person as the target, although the TYPE is admitted', () => {
    // The whole reason the mechanism exists: `targetTypes` is `['person']`, and a
    // human person is a person.
    expect(satisfiesEndpointConstraint(PORTRAYS, 'target', { identityKind: 'human_person' })).toBe(
      false
    );
  });

  it('rejects an entity with no identity kind', () => {
    // Must match the server, which treats an absent value as a non-member. An
    // identity whose kind was never established is not a portrayer.
    expect(satisfiesEndpointConstraint(PORTRAYS, 'source', {})).toBe(false);
  });

  it('rejects an unknown recurring identity as either endpoint', () => {
    for (const endpoint of ['source', 'target'] as const) {
      expect(
        satisfiesEndpointConstraint(PORTRAYS, endpoint, {
          identityKind: 'unknown_recurring_identity',
        })
      ).toBe(false);
    }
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
    const other = relationshipType({ source: { fields: { franchise: ['marvel'] } } });
    expect(satisfiesEndpointConstraint(other, 'source', { identityKind: 'human_person' })).toBe(
      true
    );
  });
});
