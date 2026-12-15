/**
 * The field vocabulary, and the distinction the whole module exists for.
 *
 * `null` means "cannot say" and `[]` means "says none". Collapsing them is not a cosmetic
 * slip: an empty picker reads as "this type has no fields you may bind", which is what makes
 * an author delete a correct binding. The server draws the same line for the same reason —
 * its `FieldSet` is ABSENT rather than empty when a type cannot be resolved, because empty
 * would fail every binding on the page.
 */

import { describe, expect, it } from 'vitest';
import type { CapabilitiesDocument } from '@/shared/api/capabilities';
import {
  GEO_FIELD_TYPES,
  MAX_TYPE_FIELDS,
  TIMELINE_FIELD_TYPES,
  counterpartTypes,
  edgeFieldOptionsFor,
  fieldOptionsFor,
  fieldOptionsForTypes,
  narrowToTypes,
  requiredFieldTypesFor,
} from '../fieldCatalog';

const DOCUMENT: CapabilitiesDocument = {
  resolvableTypes: {
    person: {
      keys: {
        fullName: { type: 'string' },
        born: { type: 'date' },
        homeTown: { type: 'geoPoint' },
        untyped: {},
      },
    },
    organization: { keys: { legalName: { type: 'string' } } },
    ghost: {},
    empty: { keys: {} },
  },
};

describe('fieldOptionsFor', () => {
  it('lists the type’s fields with their declared tokens, sorted by name', () => {
    expect(fieldOptionsFor(DOCUMENT, 'person')).toEqual([
      { name: 'born', type: 'date' },
      { name: 'fullName', type: 'string' },
      { name: 'homeTown', type: 'geoPoint' },
      { name: 'untyped', type: null },
    ]);
  });

  it('returns NULL — not an empty list — when the answer is not knowable', () => {
    // No document yet.
    expect(fieldOptionsFor(undefined, 'person')).toBeNull();
    // A document that names no such type.
    expect(fieldOptionsFor(DOCUMENT, 'nope')).toBeNull();
    // A type entry with no `keys` map at all: the projection said nothing about its fields.
    expect(fieldOptionsFor(DOCUMENT, 'ghost')).toBeNull();
    // And no entity type id to ask about.
    expect(fieldOptionsFor(DOCUMENT, '')).toBeNull();
  });

  it('returns an EMPTY list when the type resolved and enumerates nothing', () => {
    // Distinct from every case above: this type answered, and the answer is "none".
    expect(fieldOptionsFor(DOCUMENT, 'empty')).toEqual([]);
  });
});

describe('narrowToTypes', () => {
  const options = fieldOptionsFor(DOCUMENT, 'person')!;

  it('narrows to a component’s required tokens', () => {
    // Which is what makes ENTITYVIEW-022 ("needs a bound field of type date…") unreachable
    // through the picker: a rule the UI cannot violate beats one it explains afterwards.
    expect(narrowToTypes(options, TIMELINE_FIELD_TYPES).map((o) => o.name)).toEqual([
      'born',
      'untyped',
    ]);
    expect(narrowToTypes(options, GEO_FIELD_TYPES).map((o) => o.name)).toEqual([
      'homeTown',
      'untyped',
    ]);
  });

  it('KEEPS a field whose type is unknown', () => {
    /*
      An absent token means the capabilities projection carried none, which says nothing
      about the field. Dropping it would hide a bindable field on the strength of a missing
      annotation — and the server would not refuse a binding to it either, because its own
      type rule needs a resolvable token too.
    */
    expect(narrowToTypes(options, ['date']).map((o) => o.name)).toContain('untyped');
  });

  it('narrows to nothing when no token is required', () => {
    expect(narrowToTypes(options, [])).toEqual(options);
  });
});

describe('requiredFieldTypesFor', () => {
  it('mirrors the server’s two typed components and nothing else', () => {
    expect(requiredFieldTypesFor('timeline')).toEqual(TIMELINE_FIELD_TYPES);
    expect(requiredFieldTypesFor('map')).toEqual(GEO_FIELD_TYPES);
    expect(requiredFieldTypesFor('field-group')).toEqual([]);
    expect(requiredFieldTypesFor('metadata-table')).toEqual([]);
  });
});

describe('counterpartTypes', () => {
  it('names the types at the OTHER end, from this page’s point of view', () => {
    expect(counterpartTypes({ sourceTypes: ['person'], targetTypes: ['title'] }, 'person')).toEqual(
      ['title']
    );
    expect(counterpartTypes({ sourceTypes: ['person'], targetTypes: ['title'] }, 'title')).toEqual([
      'person',
    ]);
  });

  it('contributes both sides when the page type sits on both', () => {
    expect(
      counterpartTypes({ sourceTypes: ['person', 'org'], targetTypes: ['person'] }, 'person')
    ).toEqual(['org']);
  });

  it('yields nothing for an UNCONSTRAINED relationship rather than guessing', () => {
    /*
      Empty endpoint lists mean unconstrained on the wire. Falling back to the page type's
      own fields would offer the wrong universe entirely — `targetFields` names fields on the
      entity at the other end.
    */
    expect(counterpartTypes({ sourceTypes: [], targetTypes: [] }, 'person')).toEqual([]);
    expect(counterpartTypes(undefined, 'person')).toEqual([]);
  });

  it('yields nothing when the page type is NOT an endpoint at all', () => {
    /*
      This is `ENTITYVIEW-020`'s shape: a section binding a relationship that can never touch
      this type, so it "can never have rows". Naming the far side's fields as columns would
      offer a vocabulary for a section that will be refused at publish — and it is the case a
      one-sided implementation gets wrong, because each endpoint list on its own looks usable.
    */
    expect(counterpartTypes({ sourceTypes: ['person'], targetTypes: ['title'] }, 'org')).toEqual(
      []
    );
  });
});

describe('fieldOptionsForTypes', () => {
  it('unions several types’ fields, deduplicated', () => {
    expect(fieldOptionsForTypes(DOCUMENT, ['person', 'organization'])?.map((o) => o.name)).toEqual([
      'born',
      'fullName',
      'homeTown',
      'legalName',
      'untyped',
    ]);
  });

  it('returns NULL when not one of the types is knowable', () => {
    expect(fieldOptionsForTypes(DOCUMENT, ['nope', 'ghost'])).toBeNull();
    expect(fieldOptionsForTypes(DOCUMENT, [])).toBeNull();
  });

  it('answers with what IS knowable when only some types resolve', () => {
    expect(fieldOptionsForTypes(DOCUMENT, ['organization', 'nope'])?.map((o) => o.name)).toEqual([
      'legalName',
    ]);
  });
});

describe('the 200-field cap', () => {
  it('is a stated LIMIT, and nothing infers "capped" from a count', () => {
    /*
      `SCHEMA-011` refuses a resolved schema above 200 at WRITE time, so a published type
      never exceeds it and there is no runtime truncation to detect. The Schema Service
      exposes no truncation marker, so keying "capped" on `keys.length === 200` would confuse
      a capped type with a drifted one — the exact conflation the architecture forbids.
    */
    expect(MAX_TYPE_FIELDS).toBe(200);
    const wide: CapabilitiesDocument = {
      resolvableTypes: {
        person: {
          keys: Object.fromEntries(
            Array.from({ length: MAX_TYPE_FIELDS }, (_, i) => [`f${i}`, { type: 'string' }])
          ),
        },
      },
    };
    // Exactly at the cap is an ordinary answer: a full list, no marker, no claim.
    expect(fieldOptionsFor(wide, 'person')).toHaveLength(MAX_TYPE_FIELDS);
  });
});

describe('edgeFieldOptionsFor', () => {
  it('is null — cannot say — when the catalog carries no field summary', () => {
    expect(edgeFieldOptionsFor(undefined)).toBeNull();
    expect(edgeFieldOptionsFor({})).toBeNull();
  });

  it('says none when the contract declares none', () => {
    expect(edgeFieldOptionsFor({ edgeFields: [] })).toEqual([]);
  });

  it('keeps declared order and reports a closed vocabulary as enum', () => {
    expect(
      edgeFieldOptionsFor({
        edgeFields: [
          { name: 'depictionScope', type: 'string', allowedValues: ['exterior', 'interior'] },
          { name: 'startDate', type: 'date', allowedValues: null },
          { name: 'note', type: 'string', allowedValues: [] },
        ],
      })
    ).toEqual([
      { name: 'depictionScope', type: 'enum' },
      { name: 'startDate', type: 'date' },
      { name: 'note', type: 'string' },
    ]);
  });
});
