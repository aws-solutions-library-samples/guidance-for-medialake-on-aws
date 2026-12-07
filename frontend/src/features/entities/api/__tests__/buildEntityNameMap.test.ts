/**
 * The wire → `id → name` fold the relationship grid reads.
 *
 * This test exists because the bug it pins reached a deployed environment. The map was
 * built from rows typed as the feature's `Entity`, which carries `id`, while
 * `useCursorPages` hands back exactly what the endpoint sent — and the entity list sends
 * `entityId`. Every lookup missed, the map was empty on every page, and each relationship
 * rendered its counterpart's raw id: "Belongs To Parent to entity-bcd89a13-…". Searching
 * the grid for a person's name returned nothing, because no name was ever in it.
 *
 * Nothing caught it. `tsc` was satisfied — `Entity['id']` is a `string`, so reading it
 * compiles no matter what arrives at runtime — and the region's own test mocks this hook,
 * so it asserted against names the mock supplied. The gap was between the wire and the
 * type, which is only observable by feeding the fold a row the API actually sent.
 *
 * So the row below is copied verbatim from `GET /entities` on a dev environment, field names intact.
 */

import { describe, expect, it } from 'vitest';

import { buildEntityNameMap } from '../relationshipPages';

/** Verbatim from `GET /entities?pageSize=2`, trimmed to the fields the fold reads. */
const WIRE_ROW = {
  entityId: 'entity-0c5ae4ea-c665-44e3-bb87-457743766b8e',
  entityTypeId: 'vendor',
  name: 'Northlight Audio',
  aliases: [],
  externalIds: {},
  metadata: {},
  status: 'active',
  assetCount: 0,
  relationshipCount: 0,
};

describe('buildEntityNameMap', () => {
  it('keys the map by the `entityId` the endpoint actually sends', () => {
    const names = buildEntityNameMap([WIRE_ROW]);

    expect(names.get('entity-0c5ae4ea-c665-44e3-bb87-457743766b8e')).toEqual({
      name: 'Northlight Audio',
      entityTypeId: 'vendor',
    });
  });

  it('resolves every row, so a grid of counterparts shows names and not ids', () => {
    const names = buildEntityNameMap([
      WIRE_ROW,
      { entityId: 'entity-bcd89a13', entityTypeId: 'studio', name: 'Aurora Drift Studios' },
      { entityId: 'entity-yuki', entityTypeId: 'crewMember', name: 'Yuki Nakamura' },
    ]);

    expect(names.size).toBe(3);
    // The two the deployed page got wrong, named explicitly.
    expect(names.get('entity-bcd89a13')?.name).toBe('Aurora Drift Studios');
    expect(names.get('entity-yuki')?.name).toBe('Yuki Nakamura');
  });

  it('does NOT key off `id`, the field the mapped `Entity` carries', () => {
    /*
      The regression itself, stated as a rule. `id` is what `toEntity` produces for the rest
      of the feature, and reaching for it here is the mistake that shipped: it is absent from
      the wire, so a fold that trusted it produced an empty map. Pinning it means a future
      refactor back to `Entity` fails here instead of on a deployed page.
    */
    const mappedShape = { id: 'entity-mapped', name: 'Mika Sandoval', entityTypeId: 'crewMember' };

    const names = buildEntityNameMap([mappedShape as never]);

    expect(names.size).toBe(0);
    expect(names.has('entity-mapped')).toBe(false);
    // And specifically not stored under a missing key, which would read as a resolved name.
    expect(names.has(undefined as never)).toBe(false);
  });

  it('skips rows with no id rather than collapsing them onto one key', () => {
    /*
      Two id-less rows must not overwrite each other under `undefined`, which would make an
      arbitrary name the resolution for every unresolvable counterpart.
    */
    const names = buildEntityNameMap([
      { name: 'No Id A', entityTypeId: 'vendor' },
      { name: 'No Id B', entityTypeId: 'vendor' },
      WIRE_ROW,
    ]);

    expect(names.size).toBe(1);
    expect([...names.values()].map((v) => v.name)).toEqual(['Northlight Audio']);
  });

  it('degrades a missing name to an empty string, never `undefined`', () => {
    /*
      The grid renders and SORTS these values. An `undefined` reaching the sentence prints
      "to undefined", and a comparator on mixed `string | undefined` orders unpredictably.
    */
    const names = buildEntityNameMap([{ entityId: 'entity-nameless' }]);

    expect(names.get('entity-nameless')).toEqual({ name: '', entityTypeId: '' });
  });

  it('holds no entries for an empty read, so the caller falls back cleanly', () => {
    expect(buildEntityNameMap([]).size).toBe(0);
  });
});
