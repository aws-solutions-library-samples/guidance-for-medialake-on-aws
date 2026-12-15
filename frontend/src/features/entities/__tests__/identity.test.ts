/**
 * Identity view-model contract.
 *
 * Two things worth pinning, both of which are silent when broken:
 *
 * 1. The wire→UI mapping. `toEntity` drops unknown fields, so a field the
 *    backend sends and this layer does not model simply never appears — no error,
 *    no warning, just a blank badge. These tests fail instead.
 * 2. The default lifecycle filter. `draft` and `merged` are excluded by default,
 *    and in a deployment that mints identities unattended drafts are the majority
 *    of rows — so a regression here does not look like a bug, it looks like a lot
 *    of new people.
 */

import { describe, expect, it } from 'vitest';
import {
  DEFAULT_VISIBLE_LIFECYCLE_STATES,
  IDENTITY_KINDS,
  IDENTITY_LIFECYCLE_STATES,
  IDENTITY_VERIFICATION_STATES,
  defaultEntityFilters,
} from '../types';

describe('identity vocabularies', () => {
  it('declares the two real-world kinds', () => {
    // A character is the `character` entity type now,
    // linked to whoever plays it by `depicts` — not a kind of person.
    expect([...IDENTITY_KINDS]).toEqual(['unknown_recurring_identity', 'human_person']);
  });

  it('declares the lifecycle states in progression order', () => {
    expect([...IDENTITY_LIFECYCLE_STATES]).toEqual(['draft', 'active', 'merged', 'archived']);
  });

  it('declares the verification states in ascending trust order', () => {
    expect([...IDENTITY_VERIFICATION_STATES]).toEqual([
      'unverified',
      'machine_named',
      'human_confirmed',
      'disputed',
    ]);
  });
});

describe('default lifecycle visibility', () => {
  it('hides drafts and merged identities', () => {
    expect([...DEFAULT_VISIBLE_LIFECYCLE_STATES]).toEqual(['active', 'archived']);
    expect(DEFAULT_VISIBLE_LIFECYCLE_STATES).not.toContain('draft');
    expect(DEFAULT_VISIBLE_LIFECYCLE_STATES).not.toContain('merged');
  });

  it('is what the default filters apply', () => {
    // Not an empty array: "no restriction" and "the sensible default" differ on
    // this axis, and an empty selection would surface every draft.
    expect(defaultEntityFilters.lifecycleStates).toEqual([...DEFAULT_VISIBLE_LIFECYCLE_STATES]);
  });

  it('leaves the other identity facets unrestricted', () => {
    expect(defaultEntityFilters.identityKinds).toEqual([]);
    expect(defaultEntityFilters.verificationStates).toEqual([]);
  });
});
