/**
 * The drop seam: a gap's id → a slot → an index and a lane → a body.
 *
 * ## Why this file exists
 *
 * The canvas knows about gaps and the model knows about indices, and NOTHING tested the
 * conversion between them. Three defects lived in that gap at once, and each of them was
 * invisible to the tests on either side of it:
 *
 * - **the off-by-one.** A gap is an INSERTION point; `moveSection` takes a DESTINATION
 *   index, and it splices the section out before inserting. For every downward move the
 *   two differ by one, so a drag onto the gap after the next section overshot it. The
 *   model's own tests were right about `moveSection`, and the canvas's tests were right
 *   about the gaps.
 * - **the duplicate ids.** Two visual slots resolved to the same index — a band's
 *   trailing gap and the next band's leading one, and the last flow gap and the add zone.
 *   dnd-kit keys droppables by id, so one rect of each pair was dropped and the target at
 *   a band boundary was dead. The canvas asserted only that there was more than one gap.
 * - **the band-boundary ambiguity.** Those two slots are not the same operation. An index
 *   alone cannot say which band the author pointed into.
 *
 * So the rows below are all about COMPOSITION: a slot, resolved against a real body, then
 * applied, then asserted on the resulting document.
 */

import { describe, expect, it } from 'vitest';
import type { ViewDefinitionBody } from '@/features/entities/view-renderer';
import {
  dropSlotId,
  parseDropSlot,
  resolveDropSlot,
  sectionDragId,
  sectionIdFromDragId,
  type DropSlot,
} from '../dropTargets';
import {
  addSection,
  moveSectionBefore,
  sectionsOf,
  setSectionGroup,
  setSectionZone,
} from '../composition';

const FLOW: ViewDefinitionBody = {
  schemaVersion: '1',
  entityTypeId: 'person',
  sections: [
    { id: 'a', component: 'map' },
    { id: 'b', component: 'timeline' },
    { id: 'c', component: 'help-block' },
  ],
} as ViewDefinitionBody;

const GROUPED: ViewDefinitionBody = {
  schemaVersion: '1',
  entityTypeId: 'person',
  groups: [
    { id: 'overview', label: 'Overview' },
    { id: 'cast', label: 'Cast' },
  ],
  sections: [
    { id: 'rail-1', component: 'metadata-table', placement: { rail: true } },
    { id: 'bio', component: 'field-group', placement: { group: 'overview' } },
    { id: 'cast-table', component: 'relationship-table', placement: { group: 'cast' } },
    { id: 'cast-list', component: 'relationship-list', placement: { group: 'cast' } },
  ],
} as ViewDefinitionBody;

const ids = (body: ViewDefinitionBody) => sectionsOf(body).map((section) => section.id);

describe('slot ids round-trip and are unique per position', () => {
  const slots: DropSlot[] = [
    { kind: 'before', sectionId: 'bio' },
    { kind: 'lane-end', groupId: 'cast' },
    { kind: 'lane-end', groupId: null },
    { kind: 'end' },
  ];

  it('parses back to the slot it was made from', () => {
    for (const slot of slots) {
      expect(parseDropSlot(dropSlotId(slot))).toEqual(slot);
    }
  });

  it('gives every slot a DIFFERENT id', () => {
    const rendered = slots.map(dropSlotId);
    expect(new Set(rendered).size).toBe(rendered.length);
  });

  it('survives a section id containing the separator', () => {
    // The contract puts no pattern on a section id, so a colon in one is legal.
    const slot: DropSlot = { kind: 'before', sectionId: 'weird:id:with:colons' };
    expect(parseDropSlot(dropSlotId(slot))).toEqual(slot);
  });

  it('refuses anything that is not a slot id', () => {
    expect(parseDropSlot('library:map')).toBeNull();
    expect(parseDropSlot('gap:2')).toBeNull();
    expect(parseDropSlot('')).toBeNull();
    expect(parseDropSlot('gap:before:')).toBeNull();
  });

  it('tells a canvas drag id apart from a library one', () => {
    expect(sectionIdFromDragId(sectionDragId('bio'))).toBe('bio');
    expect(sectionIdFromDragId('library:map')).toBeNull();
    expect(sectionIdFromDragId('section:')).toBeNull();
  });
});

describe('resolution against the live body', () => {
  it('a before-slot resolves to that section’s index and lane', () => {
    expect(resolveDropSlot(GROUPED, { kind: 'before', sectionId: 'cast-table' })).toEqual({
      index: 2,
      groupId: 'cast',
      zone: null,
    });
  });

  it('a lane-end slot resolves one PAST the lane’s last member', () => {
    expect(resolveDropSlot(GROUPED, { kind: 'lane-end', groupId: 'cast' })).toEqual({
      index: 4,
      groupId: 'cast',
      zone: null,
    });
    // Overview holds one section, at index 1.
    expect(resolveDropSlot(GROUPED, { kind: 'lane-end', groupId: 'overview' })).toEqual({
      index: 2,
      groupId: 'overview',
      zone: null,
    });
  });

  it('an EMPTY band appends at the end of the definition, keeping its lane', () => {
    const withEmpty = {
      ...GROUPED,
      groups: [...GROUPED.groups!, { id: 'assets', label: 'Assets' }],
    } as ViewDefinitionBody;
    expect(resolveDropSlot(withEmpty, { kind: 'lane-end', groupId: 'assets' })).toEqual({
      index: 4,
      groupId: 'assets',
      zone: null,
    });
  });

  it('the rail is not part of any content lane', () => {
    // `rail-1` sits at index 0 and carries no group, so the groupless lane-end must not
    // resolve to "just after the rail section".
    expect(resolveDropSlot(GROUPED, { kind: 'lane-end', groupId: null })).toEqual({
      index: 4,
      // A grouped view has no groupless lane; the fallback is its first band.
      groupId: 'overview',
      zone: null,
    });
  });

  it('a slot naming a section that is gone appends rather than guessing', () => {
    expect(resolveDropSlot(FLOW, { kind: 'before', sectionId: 'deleted' })).toEqual({
      index: 3,
      groupId: null,
      zone: null,
    });
  });

  it('a slot naming a band that is gone appends, in a declared band', () => {
    // Not "some other band that happens to be nearby": an undeclared lane resolves like
    // the groupless flow, and a grouped view then names the band the model would coerce to.
    expect(resolveDropSlot(GROUPED, { kind: 'lane-end', groupId: 'deleted' })).toEqual({
      index: 4,
      groupId: 'overview',
      zone: null,
    });
  });
});

describe('a resolved slot applied to the body — the whole point', () => {
  it('a DOWNWARD drag lands exactly where the gap was', () => {
    /*
      `[a, b, c]`, dragging `a` onto the gap before `c`. The naive version passed the gap
      index straight to `moveSection`, which removes `a` first — so index 2 in `[b, c]`
      put it after `c` and every downward drag overshot by one.
    */
    const { index } = resolveDropSlot(FLOW, { kind: 'before', sectionId: 'c' });
    expect(ids(moveSectionBefore(FLOW, 'a', index))).toEqual(['b', 'a', 'c']);
  });

  it('an UPWARD drag lands exactly where the gap was', () => {
    const { index } = resolveDropSlot(FLOW, { kind: 'before', sectionId: 'a' });
    expect(ids(moveSectionBefore(FLOW, 'c', index))).toEqual(['c', 'a', 'b']);
  });

  it('a drag onto the end slot appends', () => {
    const { index } = resolveDropSlot(FLOW, { kind: 'end' });
    expect(ids(moveSectionBefore(FLOW, 'a', index))).toEqual(['b', 'c', 'a']);
  });

  it('a drag onto the gap a section already occupies changes NOTHING', () => {
    // Same body identity, so a cancelled-looking drag cannot mark the draft dirty.
    const { index } = resolveDropSlot(FLOW, { kind: 'before', sectionId: 'b' });
    expect(moveSectionBefore(FLOW, 'b', index)).toBe(FLOW);
  });

  it('the two slots at a band boundary place a drop in DIFFERENT bands', () => {
    /*
      The ambiguity an index cannot express. The gap after Overview's last section and the
      gap before Cast's first are the same position on screen and the same definition
      index — and they are two different operations.
    */
    const above = resolveDropSlot(GROUPED, { kind: 'lane-end', groupId: 'overview' });
    const below = resolveDropSlot(GROUPED, { kind: 'before', sectionId: 'cast-table' });
    expect(above.index).toBe(below.index);
    expect(above.groupId).toBe('overview');
    expect(below.groupId).toBe('cast');

    const joinedAbove = addSection(GROUPED, 'map', above.index);
    const settledAbove = setSectionGroup(joinedAbove.body, joinedAbove.section.id, above.groupId);
    const joinedBelow = addSection(GROUPED, 'map', below.index);
    const settledBelow = setSectionGroup(joinedBelow.body, joinedBelow.section.id, below.groupId);

    const placementOf = (body: ViewDefinitionBody, id: string) =>
      sectionsOf(body).find((section) => section.id === id)?.placement;
    expect(placementOf(settledAbove, joinedAbove.section.id)).toEqual({ group: 'overview' });
    expect(placementOf(settledBelow, joinedBelow.section.id)).toEqual({ group: 'cast' });
  });

  it('a drop into an EMPTY band puts the section in that band', () => {
    const withEmpty = {
      ...GROUPED,
      groups: [...GROUPED.groups!, { id: 'assets', label: 'Assets' }],
    } as ViewDefinitionBody;
    const { index, groupId } = resolveDropSlot(withEmpty, { kind: 'lane-end', groupId: 'assets' });
    const added = addSection(withEmpty, 'map', index);
    const settled = setSectionGroup(added.body, added.section.id, groupId);
    expect(
      sectionsOf(settled).find((section) => section.id === added.section.id)?.placement
    ).toEqual({ group: 'assets' });
  });

  it('a section dragged OUT of one band into another leaves the first', () => {
    const { index, groupId } = resolveDropSlot(GROUPED, { kind: 'before', sectionId: 'bio' });
    const moved = setSectionGroup(
      moveSectionBefore(GROUPED, 'cast-list', index),
      'cast-list',
      groupId
    );
    expect(ids(moved)).toEqual(['rail-1', 'cast-list', 'bio', 'cast-table']);
    expect(sectionsOf(moved).find((section) => section.id === 'cast-list')?.placement).toEqual({
      group: 'overview',
    });
  });
});

describe('column drops', () => {
  const THREE: ViewDefinitionBody = {
    schemaVersion: '1',
    entityTypeId: 'person',
    arrangement: 'stacked',
    groups: [{ id: 'g', label: 'G', columns: 'three' }],
    sections: [
      { id: 'a1', component: 'map', placement: { group: 'g', zone: 'a' } },
      { id: 'b1', component: 'timeline', placement: { group: 'g', zone: 'b' } },
      { id: 'b2', component: 'help-block', placement: { group: 'g', zone: 'b' } },
    ],
  } as ViewDefinitionBody;

  it('round-trips a zone-end slot, including a group id with a colon', () => {
    for (const slot of [
      { kind: 'zone-end', groupId: 'g', zone: 'c' },
      { kind: 'zone-end', groupId: null, zone: 'a' },
      { kind: 'zone-end', groupId: 'we:ird', zone: 'b' },
    ] as DropSlot[]) {
      expect(parseDropSlot(dropSlotId(slot))).toEqual(slot);
    }
    expect(parseDropSlot('gap:zone-end:x:g')).toBeNull();
    expect(parseDropSlot('gap:zone-end:ab')).toBeNull();
  });

  it('a before-slot joins the column of the section it precedes', () => {
    expect(resolveDropSlot(THREE, { kind: 'before', sectionId: 'b2' })).toEqual({
      index: 2,
      groupId: 'g',
      zone: 'b',
    });
  });

  it('a zone-end slot resolves one past the column’s last member and names the column', () => {
    expect(resolveDropSlot(THREE, { kind: 'zone-end', groupId: 'g', zone: 'b' })).toEqual({
      index: 3,
      groupId: 'g',
      zone: 'b',
    });
  });

  it('an empty column goes after the lane’s last member', () => {
    expect(resolveDropSlot(THREE, { kind: 'zone-end', groupId: 'g', zone: 'c' })).toEqual({
      index: 3,
      groupId: 'g',
      zone: 'c',
    });
  });

  it('dragging into another column moves only the zone and keeps width and group', () => {
    const slot: DropSlot = { kind: 'zone-end', groupId: 'g', zone: 'c' };
    const withSpan = {
      ...THREE,
      sections: THREE.sections!.map((section) =>
        section.id === 'a1'
          ? { ...section, placement: { group: 'g', zone: 'a', span: 2 } }
          : section
      ),
    } as ViewDefinitionBody;
    const { index, groupId, zone } = resolveDropSlot(withSpan, slot);
    const moved = setSectionGroup(moveSectionBefore(withSpan, 'a1', index), 'a1', groupId);
    const placed = zone === null ? moved : setSectionZone(moved, 'a1', zone);
    expect(sectionsOf(placed).find((section) => section.id === 'a1')?.placement).toEqual({
      group: 'g',
      zone: 'c',
      span: 2,
    });
  });

  it('reordering inside a column keeps the zone it already had', () => {
    const { index, groupId, zone } = resolveDropSlot(THREE, { kind: 'before', sectionId: 'b1' });
    const moved = setSectionGroup(moveSectionBefore(THREE, 'b2', index), 'b2', groupId);
    const placed = zone === null ? moved : setSectionZone(moved, 'b2', zone);
    expect(ids(placed)).toEqual(['a1', 'b2', 'b1']);
    expect(sectionsOf(placed).find((section) => section.id === 'b2')?.placement).toEqual({
      group: 'g',
      zone: 'b',
    });
  });

  it('a single-column lane has no column to choose', () => {
    const one = {
      ...THREE,
      groups: [{ id: 'g', label: 'G', columns: 'one' }],
    } as ViewDefinitionBody;
    expect(resolveDropSlot(one, { kind: 'before', sectionId: 'b2' }).zone).toBeNull();
  });
});
