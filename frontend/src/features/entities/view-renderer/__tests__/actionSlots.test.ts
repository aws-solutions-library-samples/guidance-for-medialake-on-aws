/**
 * Reading the server-evaluated action set, and building a launch payload.
 *
 * Two modules, one suite, because they are two halves of one contract: `actionSlots.ts`
 * decides WHICH slot a container draws and `workflowLaunch.ts` decides what that slot sends.
 * A row that got the grouping right and the payload wrong is a workflow acting on the wrong
 * thing, so the seam between them is worth exercising in one place.
 *
 * The AC's payload table is the spine of the second half:
 *
 * > header/section = entity; row = entity + target ref; selection = entity + asset ids
 *
 * and it is asserted with EXACT KEY SETS rather than `toMatchObject`, because the failure
 * this prevents is an EXTRA key — a row payload that also carried `assetIds`, say — which
 * `toMatchObject` cannot see. The contract's own conformance suite
 * (`contracts/tests/test_entity_workflow_launch.py`) enforces the same table from the other
 * side; if these two ever disagree, one of them is describing a payload nobody sends.
 */

import { describe, expect, it } from 'vitest';
import {
  ACTION_PLACEMENTS,
  hasAnySlot,
  offeredSlots,
  slotKey,
  slotLabel,
  slotsForPlacement,
  slotsForSection,
} from '../actionSlots';
import {
  EXECUTION_STATUS_ROUTE,
  LAUNCH_SOURCE,
  assetRowTarget,
  buildLaunchInput,
  executionStatusHref,
  relationshipRowTarget,
} from '../workflowLaunch';
import type { ContextSummary, ContextSummaryActionSlot } from '../../api';

function slot(overrides: Partial<ContextSummaryActionSlot> = {}): ContextSummaryActionSlot {
  return {
    slotId: 'header:0',
    placement: 'header',
    actionType: 'workflow-trigger',
    workflowId: 'wf-a',
    ...overrides,
  };
}

function summary(overrides: Partial<ContextSummary> = {}): ContextSummary {
  return {
    entityId: 'ent-1',
    entityType: 'person',
    view: { entityType: 'person', scope: 'tenant', version: 3, rung: 'tenant' },
    counts: { relationships: [], assets: { total: 0, byType: [] } },
    ancestry: [],
    actions: {},
    ...overrides,
  } as ContextSummary;
}

// Reading the set — fail-closed, and the two shapes of "nothing"

describe('offeredSlots (the fail-closed read)', () => {
  it('returns the array the server sent', () => {
    const slots = [slot()];
    expect(offeredSlots(summary({ actionSlots: slots }))).toEqual(slots);
  });

  /**
   * `undefined` is a PRE-5.3 deployment (the key did not exist), `[]` is a current one that
   * evaluated and offers nothing. Both mean "offer nothing" to a renderer, which is what
   * lets this feature ship without a coordinated deploy.
   */
  it('is empty for an absent key, an absent summary, and an empty array', () => {
    expect(offeredSlots(summary())).toEqual([]);
    expect(offeredSlots(undefined)).toEqual([]);
    expect(offeredSlots(summary({ actionSlots: [] }))).toEqual([]);
  });

  /**
   * A proxy, a stale service worker or a mocked fixture can send a non-array. This crosses a
   * network boundary, so `.filter` on it would be a `TypeError` inside a render — an entity
   * page replaced by an error boundary because of a malformed optional key.
   */
  it('is empty for a non-array value rather than throwing', () => {
    for (const bad of [null, 'header', 7, {}]) {
      const hostile = { ...summary(), actionSlots: bad } as unknown as ContextSummary;
      expect(offeredSlots(hostile)).toEqual([]);
    }
  });
});

describe('slotsForPlacement', () => {
  const slots = [
    slot({ slotId: 'header:0' }),
    slot({ slotId: 'section:1', placement: 'section', sectionId: 's1' }),
    slot({ slotId: 'row:2', placement: 'row', sectionId: 's1' }),
    slot({ slotId: 'selection:3', placement: 'selection', sectionId: 's1' }),
    slot({ slotId: 'header:4', workflowId: 'wf-b' }),
  ];

  it.each(ACTION_PLACEMENTS)('selects only %s slots', (placement) => {
    const selected = slotsForPlacement(summary({ actionSlots: slots }), placement);
    expect(selected.every((s) => s.placement === placement)).toBe(true);
    expect(selected.length).toBeGreaterThan(0);
  });

  /**
   * SERVER order, which is definition order — the order the author arranged them in. No
   * client sort: sorting by label would silently override an author's sequencing, and
   * sorting by id would be arbitrary.
   */
  it('preserves server order', () => {
    expect(
      slotsForPlacement(summary({ actionSlots: slots }), 'header').map((s) => s.slotId)
    ).toEqual(['header:0', 'header:4']);
  });

  it('is empty for a placement nothing was offered at', () => {
    expect(slotsForPlacement(summary({ actionSlots: [slot()] }), 'row')).toEqual([]);
  });
});

describe('slotsForSection', () => {
  const slots = [
    slot({ slotId: 'row:0', placement: 'row', sectionId: 'assets' }),
    slot({ slotId: 'row:1', placement: 'row', sectionId: 'credits' }),
    slot({ slotId: 'selection:2', placement: 'selection', sectionId: 'assets' }),
  ];

  it('matches on BOTH placement and section', () => {
    const found = slotsForSection(summary({ actionSlots: slots }), 'row', 'assets');
    expect(found.map((s) => s.slotId)).toEqual(['row:0']);
  });

  /** A section must never draw a sibling section's action. */
  it('does not leak another section\u2019s slot', () => {
    expect(slotsForSection(summary({ actionSlots: slots }), 'row', 'credits')).toHaveLength(1);
    expect(slotsForSection(summary({ actionSlots: slots }), 'row', 'nope')).toEqual([]);
  });

  /**
   * A malformed entry with no `sectionId` must not match EVERY section. The naive
   * implementation — comparing `slot.sectionId === sectionId` with both undefined — would
   * put an orphan slot in every section's toolbar at once.
   */
  it('never matches a slot with no sectionId', () => {
    const orphan = [slot({ slotId: 'row:0', placement: 'row' })];
    expect(slotsForSection(summary({ actionSlots: orphan }), 'row', 'assets')).toEqual([]);
  });

  it('is empty for an absent section id', () => {
    expect(slotsForSection(summary({ actionSlots: slots }), 'row', undefined)).toEqual([]);
    expect(slotsForSection(summary({ actionSlots: slots }), 'row', '')).toEqual([]);
  });

  /**
   * The dangerous PAIR: the caller has no section id AND a malformed slot has none either.
   *
   * `slot.sectionId === sectionId` is `undefined === undefined`, which is TRUE — so without
   * the early return an orphan slot would be handed to a caller that named no section at all.
   * The two rows above cannot reach this (their fixtures all carry section ids), which is why
   * the guard survived a mutation until this row existed.
   */
  it('never matches undefined against undefined', () => {
    const orphan = [slot({ slotId: 'row:0', placement: 'row' })];
    expect(slotsForSection(summary({ actionSlots: orphan }), 'row', undefined)).toEqual([]);
    expect(slotsForSection(summary({ actionSlots: orphan }), 'row', '')).toEqual([]);
  });
});

describe('slotLabel', () => {
  it('prefers the author\u2019s label', () => {
    expect(slotLabel(slot({ label: 'Rebuild proxies' }))).toBe('Rebuild proxies');
  });

  /**
   * The workflow id, not a translated placeholder. It is what the author bound, so it always
   * means something to whoever wrote the definition — and it is never empty. "Untitled
   * workflow" would hide which workflow the item runs, on the one control where that is the
   * only thing worth knowing.
   */
  it('falls back to the workflow id for an absent, blank or whitespace label', () => {
    expect(slotLabel(slot())).toBe('wf-a');
    expect(slotLabel(slot({ label: '' }))).toBe('wf-a');
    expect(slotLabel(slot({ label: '   ' }))).toBe('wf-a');
  });

  it('does not trim a real label\u2019s interior', () => {
    expect(slotLabel(slot({ label: 'Re-run  OCR' }))).toBe('Re-run  OCR');
  });
});

describe('hasAnySlot and slotKey', () => {
  it('hasAnySlot is false for every shape of nothing', () => {
    expect(hasAnySlot(undefined)).toBe(false);
    expect(hasAnySlot(summary())).toBe(false);
    expect(hasAnySlot(summary({ actionSlots: [] }))).toBe(false);
  });

  it('hasAnySlot is true for any placement', () => {
    expect(hasAnySlot(summary({ actionSlots: [slot({ placement: 'row' })] }))).toBe(true);
  });

  /**
   * The key must be the SLOT id, not the workflow id: a definition may legally bind the same
   * workflow twice with different labels, and two React children with one key is a silently
   * dropped menu item.
   */
  it('slotKey distinguishes two slots binding the same workflow', () => {
    const a = slot({ slotId: 'header:0', workflowId: 'wf-a', label: 'Fast' });
    const b = slot({ slotId: 'header:1', workflowId: 'wf-a', label: 'Slow' });
    expect(slotKey(a)).not.toBe(slotKey(b));
  });
});

// The payload — the AC's per-placement table, with EXACT key sets

const ENTITY_ID = 'ent-9f2c';

/**
 * `rest` is a TUPLE, not a defaulted parameter — and that distinction is the point.
 *
 * `sum: ContextSummary | undefined = summary()` reads correctly and is wrong: a default
 * parameter fires on an EXPLICIT `undefined` too, so the "summary has not arrived" row below
 * silently received the default summary and asserted the wrong branch. A variadic tuple is
 * the only way JavaScript distinguishes "not passed" from "passed undefined", which is
 * exactly the distinction that row exists to test.
 */
function build(
  s: ContextSummaryActionSlot,
  context: Parameters<typeof buildLaunchInput>[0]['context'],
  ...rest: [] | [ContextSummary | undefined]
) {
  const sum = rest.length === 0 ? summary() : rest[0];
  return buildLaunchInput({ slot: s, entityId: ENTITY_ID, summary: sum, context });
}

describe('buildLaunchInput — header/section = entity', () => {
  it('a header payload carries the entity and the view echo, and NOTHING else', () => {
    const input = build(slot(), { placement: 'header' });

    expect(input).toEqual({
      source: LAUNCH_SOURCE,
      slotId: 'header:0',
      placement: 'header',
      entity: { entityId: ENTITY_ID, entityTypeId: 'person' },
      view: { scope: 'tenant', version: 3 },
    });
  });

  it('a header payload drops a stray sectionId the slot carried', () => {
    const input = build(slot({ sectionId: 'assets' }), { placement: 'header' });
    expect('sectionId' in input).toBe(false);
  });

  it('a section payload adds the sectionId and nothing else', () => {
    const input = build(slot({ slotId: 'section:1', placement: 'section', sectionId: 'assets' }), {
      placement: 'section',
    });

    expect(Object.keys(input).sort()).toEqual([
      'entity',
      'placement',
      'sectionId',
      'slotId',
      'source',
      'view',
    ]);
    expect(input.sectionId).toBe('assets');
  });

  /**
   * From the SLOT, never from the caller. The server withholds a slot whose section does not
   * resolve, so the slot's own value is the one the offer was made about — letting a call
   * site pass its own would let one section's toolbar launch another section's slot.
   */
  it('takes sectionId from the slot, not from the container', () => {
    const input = build(slot({ placement: 'section', sectionId: 'the-real-one' }), {
      placement: 'section',
    });
    expect(input.sectionId).toBe('the-real-one');
  });
});

describe('buildLaunchInput — row = entity + target ref', () => {
  const rowSlot = slot({ slotId: 'row:2', placement: 'row', sectionId: 'assets' });

  it('carries the page entity AND the row target', () => {
    const input = build(rowSlot, {
      placement: 'row',
      target: { kind: 'asset', id: 'asset-1' },
    });

    expect(Object.keys(input).sort()).toEqual([
      'entity',
      'placement',
      'sectionId',
      'slotId',
      'source',
      'target',
      'view',
    ]);
    // The PAGE entity, not the row's counterpart — a row action on a person's filmography
    // names both, and dropping the person loses which page it was launched from.
    expect(input.entity.entityId).toBe(ENTITY_ID);
    expect(input.target).toEqual({ kind: 'asset', id: 'asset-1' });
  });

  it('never carries assetIds', () => {
    const input = build(rowSlot, { placement: 'row', target: { kind: 'entity', id: 'ent-2' } });
    expect('assetIds' in input).toBe(false);
  });

  /**
   * OMITTED, not `undefined`. `JSON.stringify` drops `undefined` silently, so a pipeline
   * reading `'relationshipId' in target` would get a different answer before and after
   * serialization — and this asserts the in-memory value already agrees with the wire.
   */
  it('omits the optional edge keys rather than sending undefined', () => {
    const input = build(rowSlot, {
      placement: 'row',
      target: { kind: 'asset', id: 'a-1', relationshipId: undefined, relationshipType: '' },
    });

    expect(Object.keys(input.target ?? {})).toEqual(['kind', 'id']);
    expect(JSON.parse(JSON.stringify(input)).target).toEqual({ kind: 'asset', id: 'a-1' });
  });
});

describe('buildLaunchInput — selection = entity + asset ids', () => {
  const selectionSlot = slot({
    slotId: 'selection:3',
    placement: 'selection',
    sectionId: 'assets',
  });

  it('carries the ids and never a target', () => {
    const input = build(selectionSlot, {
      placement: 'selection',
      assetIds: ['asset-1', 'asset-2'],
    });

    expect(Object.keys(input).sort()).toEqual([
      'assetIds',
      'entity',
      'placement',
      'sectionId',
      'slotId',
      'source',
      'view',
    ]);
    expect(input.assetIds).toEqual(['asset-1', 'asset-2']);
  });

  /**
   * COPIED. The array comes from React state that the section keeps mutating (a tick, a
   * prune), and a payload holding the live reference would be a request body that changes
   * after it was built.
   */
  it('copies the id array rather than aliasing the caller\u2019s state', () => {
    const live = ['asset-1'];
    const input = build(selectionSlot, { placement: 'selection', assetIds: live });
    live.push('asset-2');
    expect(input.assetIds).toEqual(['asset-1']);
  });
});

describe('buildLaunchInput — the view echo and the entity type', () => {
  /**
   * `entityId` comes from the ROUTE, never from `summary.entityId`: the summary is a fetch
   * that can be absent or stale, and the entity the reader is looking at is the one the route
   * resolved.
   */
  it('uses the route entity id even when the summary names a different one', () => {
    const stale = summary({ entityId: 'ent-somebody-else' });
    expect(build(slot(), { placement: 'header' }, stale).entity.entityId).toBe(ENTITY_ID);
  });

  /**
   * Explicit nulls, not omitted keys. "We do not know which version offered this" is a fact
   * worth recording on a run, and the contract admits nulls there for the fallback rung.
   */
  it('records explicit nulls when the summary has not arrived', () => {
    const input = build(slot(), { placement: 'header' }, undefined);
    expect(input.view).toEqual({ scope: null, version: null });
    expect(input.entity.entityTypeId).toBeNull();
  });

  it('records explicit nulls on the fallback rung', () => {
    const fallback = summary({
      entityType: null,
      view: { entityType: null, scope: null, version: null, rung: 'fallback' },
    });
    const input = build(slot(), { placement: 'header' }, fallback);
    expect(input.view).toEqual({ scope: null, version: null });
    expect(input.entity.entityTypeId).toBeNull();
  });

  it('records the platform rung faithfully', () => {
    const platform = summary({
      view: { entityType: 'person', scope: 'platform', version: 9, rung: 'platform' },
    });
    expect(build(slot(), { placement: 'header' }, platform).view).toEqual({
      scope: 'platform',
      version: 9,
    });
  });
});

// Row targets and the deep link

describe('row targets', () => {
  it('a relationship row names a counterpart ENTITY, with the edge', () => {
    expect(
      relationshipRowTarget({
        relationshipId: 'rel-1',
        relationshipType: 'appearsIn',
        counterpart: { entityId: 'ent-2' },
      })
    ).toEqual({
      kind: 'entity',
      id: 'ent-2',
      relationshipId: 'rel-1',
      relationshipType: 'appearsIn',
    });
  });

  it('an asset row names an ASSET, with the edge', () => {
    expect(
      assetRowTarget({ relationshipId: 'rel-2', assetId: 'asset-9', relationshipType: 'depicts' })
    ).toEqual({
      kind: 'asset',
      id: 'asset-9',
      relationshipId: 'rel-2',
      relationshipType: 'depicts',
    });
  });

  /**
   * The two `kind`s are the reason the field exists: without it a pipeline would have to
   * guess from the id's shape, and the two tables' rows are otherwise indistinguishable.
   */
  it('the two kinds differ, which is the whole point of the field', () => {
    const rel = relationshipRowTarget({
      relationshipId: 'r',
      relationshipType: 't',
      counterpart: { entityId: 'e' },
    });
    const asset = assetRowTarget({ relationshipId: 'r', assetId: 'a', relationshipType: 't' });
    expect(rel.kind).not.toBe(asset.kind);
  });
});

describe('executionStatusHref', () => {
  it('deep-links the run on the executions surface', () => {
    expect(executionStatusHref('manual-42')).toBe(
      `${EXECUTION_STATUS_ROUTE}?executionId=manual-42`
    );
  });

  it('encodes an id that needs it', () => {
    expect(executionStatusHref('a b&c')).toBe(`${EXECUTION_STATUS_ROUTE}?executionId=a%20b%26c`);
  });

  /**
   * The route is the one `routes/_layout/workflows/executions.tsx` validates `executionId`
   * on — pinned as a literal so a rename there does not silently produce a link to nowhere.
   */
  it('points at the executions route', () => {
    expect(EXECUTION_STATUS_ROUTE).toBe('/workflows/executions');
  });
});
