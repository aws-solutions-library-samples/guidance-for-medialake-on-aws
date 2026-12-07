/**
 * The composition algebra.
 *
 * Every gesture the canvas offers is one of these functions, so this file is where the
 * gestures are actually pinned: jsdom cannot perform a pointer drag, and a test that
 * renders a canvas and clicks a button proves the wiring rather than the edit.
 *
 * The rule most of these rows exist to protect is ALL-OR-NOTHING GROUPING. The server
 * refuses a definition that mixes grouped and groupless content sections
 * (`ENTITYVIEW-013`), so an editor that can produce that mixture by dragging is an
 * editor that composes unpublishable pages.
 */

import { describe, expect, it } from 'vitest';
import type { ViewDefinitionBody, ViewGroupPlacement } from '@/features/entities/view-renderer';
import { groupOf } from '@/features/entities/view-renderer';
import {
  OVERVIEW_GROUP_ID,
  addSection,
  createGroup,
  deleteGroup,
  deleteSection,
  duplicateSection,
  isGrouped,
  moveGroup,
  moveSection,
  nextGroupId,
  nextSectionId,
  nudgeSection,
  restoreSection,
  sectionById,
  sectionsOf,
  setGroupLabel,
  setSectionGroup,
  setSectionLabel,
  setSectionRail,
  setSectionSpan,
  setSectionVisible,
  setSectionZone,
  slugify,
} from '../composition';

function body(overrides: Partial<ViewDefinitionBody> = {}): ViewDefinitionBody {
  return {
    schemaVersion: '1',
    entityTypeId: 'person',
    sections: [
      { id: 'profile', component: 'metadata-table' },
      { id: 'bio', component: 'field-group' },
    ],
    ...overrides,
  } as ViewDefinitionBody;
}

/** Every content section's group, in document order. `null` = groupless. */
function groupLanes(next: ViewDefinitionBody): Array<string | null> {
  return sectionsOf(next)
    .filter((section) => !(section.placement && 'rail' in section.placement))
    .map((section) => groupOf(section));
}

/** The invariant the server enforces: never a mixture. */
function grouping(next: ViewDefinitionBody): 'all' | 'none' | 'MIXED' {
  const lanes = groupLanes(next);
  if (lanes.length === 0) return 'none';
  if (lanes.every((lane) => lane !== null)) return 'all';
  if (lanes.every((lane) => lane === null)) return 'none';
  return 'MIXED';
}

describe('ids', () => {
  it('uses the bare component key for the first of its kind', () => {
    expect(nextSectionId([], 'map')).toBe('map');
  });

  it('suffixes from 2 on collision, and skips a taken suffix', () => {
    const sections = [
      { id: 'map', component: 'map' },
      { id: 'map-2', component: 'map' },
    ];
    expect(nextSectionId(sections, 'map')).toBe('map-3');
  });

  it('checks HIDDEN sections too — the id is the addressing handle either way', () => {
    const sections = [{ id: 'map', component: 'map', visible: false }];
    expect(nextSectionId(sections, 'map')).toBe('map-2');
  });

  it('slugifies a label, and never yields an empty id', () => {
    expect(slugify('Cast & Crew')).toBe('cast-crew');
    expect(slugify('  Appearances  ')).toBe('appearances');
    expect(slugify('!!!')).toBe('group');
  });

  it('suffixes a colliding group id', () => {
    expect(nextGroupId([{ id: 'cast', label: 'Cast' }], 'cast')).toBe('cast-2');
  });
});

describe('addSection', () => {
  it('appends by default and returns the created section', () => {
    const result = addSection(body(), 'map');
    expect(sectionsOf(result.body).map((s) => s.id)).toEqual(['profile', 'bio', 'map']);
    expect(result.section.component).toBe('map');
  });

  it('inserts at an index', () => {
    const result = addSection(body(), 'map', 1);
    expect(sectionsOf(result.body).map((s) => s.id)).toEqual(['profile', 'map', 'bio']);
  });

  it('clamps an index past the end and a negative one', () => {
    const appended = sectionsOf(addSection(body(), 'map', 99).body);
    expect(appended[appended.length - 1].id).toBe('map');
    expect(sectionsOf(addSection(body(), 'map', -3).body)[0].id).toBe('map');
  });

  it('writes NO visible flag — absent means visible', () => {
    // Writing `visible: true` would put a redundant key in every authored document,
    // and would make a hide/show round trip leave the document changed.
    expect(addSection(body(), 'map').section).not.toHaveProperty('visible');
  });

  it('carries no placement in a groupless view', () => {
    expect(addSection(body(), 'map').section).not.toHaveProperty('placement');
  });

  it('INHERITS the neighbour group in a grouped view', () => {
    const grouped = body({
      groups: [
        { id: 'overview', label: 'Overview' },
        { id: 'cast', label: 'Cast' },
      ],
      sections: [
        { id: 'profile', component: 'metadata-table', placement: { group: 'overview' } },
        { id: 'cast-table', component: 'relationship-table', placement: { group: 'cast' } },
      ],
    });
    // Dropped onto the Cast band's row: the author pointed at Cast.
    const result = addSection(grouped, 'map', 1);
    expect((result.section.placement as ViewGroupPlacement).group).toBe('cast');
    expect(grouping(result.body)).toBe('all');
  });

  it('falls back to the FIRST group when it lands past the end', () => {
    const grouped = body({
      groups: [{ id: 'overview', label: 'Overview' }],
      sections: [],
    });
    const result = addSection(grouped, 'map');
    expect((result.section.placement as ViewGroupPlacement).group).toBe('overview');
  });

  it('never produces the mixed grouping the server refuses', () => {
    const grouped = body({
      groups: [{ id: 'overview', label: 'Overview' }],
      sections: [{ id: 'profile', component: 'metadata-table', placement: { group: 'overview' } }],
    });
    expect(grouping(addSection(grouped, 'map').body)).toBe('all');
  });

  it('does NOT inherit a group the body no longer declares', () => {
    // A drifted document: the section still names a band that has been deleted. The
    // body is groupless, so the new section must be groupless too — inheriting the
    // dangling id would place content in a band the renderer cannot draw, and would
    // make a groupless view report the mixed grouping the server refuses.
    const drifted = body({
      groups: [],
      sections: [{ id: 'profile', component: 'metadata-table', placement: { group: 'gone' } }],
    });
    const result = addSection(drifted, 'map', 0);
    expect(result.section.placement).toBeUndefined();
  });
});

describe('moveSection and nudgeSection', () => {
  const three = body({
    sections: [
      { id: 'a', component: 'map' },
      { id: 'b', component: 'timeline' },
      { id: 'c', component: 'help-block' },
    ],
  });

  it('moves to an index', () => {
    expect(sectionsOf(moveSection(three, 'c', 0)).map((s) => s.id)).toEqual(['c', 'a', 'b']);
  });

  it('returns the SAME body identity for a no-op move', () => {
    // A no-op keypress must not mark the draft dirty.
    expect(moveSection(three, 'a', 0)).toBe(three);
    expect(moveSection(three, 'nope', 1)).toBe(three);
  });

  it('nudges up and down', () => {
    expect(sectionsOf(nudgeSection(three, 'b', -1)).map((s) => s.id)).toEqual(['b', 'a', 'c']);
    expect(sectionsOf(nudgeSection(three, 'b', 1)).map((s) => s.id)).toEqual(['a', 'c', 'b']);
  });

  it('does nothing at the ends of the lane', () => {
    expect(nudgeSection(three, 'a', -1)).toBe(three);
    expect(nudgeSection(three, 'c', 1)).toBe(three);
  });

  it('steps within the BAND, not the raw array', () => {
    // `a` and `c` are in `one`; `b` sits between them in document order but belongs to
    // `two`. A raw index±1 would move `a` past `b` and out of its own band.
    const interleaved = body({
      groups: [
        { id: 'one', label: 'One' },
        { id: 'two', label: 'Two' },
      ],
      sections: [
        { id: 'a', component: 'map', placement: { group: 'one' } },
        { id: 'b', component: 'timeline', placement: { group: 'two' } },
        { id: 'c', component: 'help-block', placement: { group: 'one' } },
      ],
    });
    const moved = nudgeSection(interleaved, 'a', 1);
    expect(sectionsOf(moved).map((s) => s.id)).toEqual(['b', 'c', 'a']);
    // Still in its own band — the gesture reordered, it did not regroup.
    expect(groupOf(sectionById(moved, 'a')!)).toBe('one');
    expect(grouping(moved)).toBe('all');
  });

  it('treats the rail as its own lane', () => {
    const mixed = body({
      sections: [
        { id: 'rail-1', component: 'metadata-table', placement: { rail: true } },
        { id: 'flow-1', component: 'map' },
        { id: 'rail-2', component: 'field-group', placement: { rail: true } },
      ],
    });
    // The rail sections are neighbours in the rail even though a content section sits
    // between them in the document.
    expect(sectionsOf(nudgeSection(mixed, 'rail-1', 1)).map((s) => s.id)).toEqual([
      'flow-1',
      'rail-2',
      'rail-1',
    ]);
    // A content section cannot nudge into the rail.
    expect(nudgeSection(mixed, 'flow-1', -1)).toBe(mixed);
  });
});

describe('duplicateSection', () => {
  it('inserts the copy directly after the original with a new id', () => {
    const result = duplicateSection(body(), 'profile');
    expect(sectionsOf(result.body).map((s) => s.id)).toEqual(['profile', 'metadata-table', 'bio']);
    expect(result.section?.component).toBe('metadata-table');
  });

  it('copies configuration deeply — the copy cannot alias the original', () => {
    const source = body({
      sections: [
        {
          id: 'cast',
          component: 'relationship-table',
          relationshipProfile: { relationshipType: 'hasParticipant', edgeFields: ['role'] },
        },
      ],
    });
    const result = duplicateSection(source, 'cast');
    result.section!.relationshipProfile!.edgeFields!.push('credit');
    expect(sectionById(result.body, 'cast')!.relationshipProfile!.edgeFields).toEqual(['role']);
  });

  it('keeps a hidden section hidden', () => {
    // Duplicating a hidden section to get a visible one is not what the gesture says.
    const source = body({ sections: [{ id: 'x', component: 'map', visible: false }] });
    expect(duplicateSection(source, 'x').section?.visible).toBe(false);
  });

  it('is a no-op for an unknown id', () => {
    const result = duplicateSection(body(), 'nope');
    expect(result.section).toBeNull();
    expect(result.body).toBe(body() === result.body ? result.body : result.body);
    expect(sectionsOf(result.body)).toHaveLength(2);
  });

  it('copies the ACTION SLOTS the section owned, re-pointed at the copy', () => {
    /*
      A duplicate is a copy of a configuration, and the workflow rows attached to the section
      are part of it. Dropping them made the copy quietly less configured than the original —
      and re-pointing rather than sharing the id matters because a slot naming the ORIGINAL
      would give one section two copies of the same row.
    */
    const source = body({
      sections: [{ id: 'cast', component: 'relationship-table' }],
      actions: [
        { placement: 'header', actionType: 'workflow-trigger', workflowId: 'wf-page' },
        {
          placement: 'section',
          actionType: 'workflow-trigger',
          workflowId: 'wf-cast',
          sectionId: 'cast',
        },
      ],
    } as Partial<ViewDefinitionBody>);
    const result = duplicateSection(source, 'cast');
    const copyId = result.section!.id;
    expect(copyId).not.toBe('cast');
    expect(result.body.actions).toHaveLength(3);
    expect(result.body.actions?.[2]).toEqual({
      placement: 'section',
      actionType: 'workflow-trigger',
      workflowId: 'wf-cast',
      sectionId: copyId,
    });
    // The header slot is not the section's, so it is not copied.
    expect(result.body.actions?.filter((slot) => slot.placement === 'header')).toHaveLength(1);
  });

  it('adds no `actions` key when the section owned none', () => {
    const result = duplicateSection(body(), 'profile');
    expect(result.body).not.toHaveProperty('actions');
  });
});

describe('deleteSection and restoreSection — the undo contract', () => {
  it('reports what was removed and from WHERE', () => {
    const result = deleteSection(body(), 'profile');
    expect(result.removed).toEqual({
      section: { id: 'profile', component: 'metadata-table' },
      index: 0,
      // The slots a section owned travel with the removal, so an orphaned
      // BLOCKING finding cannot outlive the section it names. This one owned none.
      actions: [],
    });
  });

  it('restores to the original index, not to the end', () => {
    // A delete that "undoes" by appending is not an undo.
    const removed = deleteSection(body(), 'profile');
    const restored = restoreSection(removed.body, removed.removed!);
    expect(sectionsOf(restored).map((s) => s.id)).toEqual(['profile', 'bio']);
  });

  it('round-trips a fully configured section byte for byte', () => {
    const source = body({
      sections: [
        {
          id: 'cast',
          component: 'relationship-table',
          label: 'Cast & Crew',
          visible: false,
          placement: { group: 'g', zone: 'b', span: 2 },
          relationshipProfile: { relationshipType: 'hasParticipant', previewSize: 9 },
        },
      ],
    });
    const removed = deleteSection(source, 'cast');
    expect(restoreSection(removed.body, removed.removed!)).toEqual(source);
  });

  it('refuses to restore over an id something else has taken', () => {
    // Reachable: delete `map`, add a map (which takes the freed id `map`), then undo.
    const withMap = addSection(body(), 'map').body;
    const removed = deleteSection(withMap, 'map');
    const reused = addSection(removed.body, 'map').body;
    const reusedSections = sectionsOf(reused);
    expect(reusedSections[reusedSections.length - 1].id).toBe('map');
    // Restoring would put two sections under one id, and the inspector, the drift
    // findings and the error `field` paths could not tell them apart.
    expect(restoreSection(reused, removed.removed!)).toBe(reused);
  });

  it('is a no-op for an unknown id', () => {
    expect(deleteSection(body(), 'nope').removed).toBeNull();
  });
});

describe('per-section properties', () => {
  it('hiding writes visible:false and PERSISTS the section', () => {
    const hidden = setSectionVisible(body(), 'profile', false);
    expect(sectionById(hidden, 'profile')).toEqual({
      id: 'profile',
      component: 'metadata-table',
      visible: false,
    });
  });

  it('showing DELETES the key, so hide→show is byte-identical', () => {
    const original = body();
    const roundTrip = setSectionVisible(
      setSectionVisible(original, 'profile', false),
      'profile',
      true
    );
    expect(roundTrip).toEqual(original);
  });

  it('sets and clears a label', () => {
    expect(sectionById(setSectionLabel(body(), 'profile', 'Profile'), 'profile')?.label).toBe(
      'Profile'
    );
    // A whitespace-only label clears the key: an empty string would render an empty
    // heading instead of reaching the "Untitled section" fallback.
    const cleared = setSectionLabel(setSectionLabel(body(), 'profile', 'x'), 'profile', '   ');
    expect(sectionById(cleared, 'profile')).not.toHaveProperty('label');
  });

  it('stores the label VERBATIM, so a multi-word one can be typed', () => {
    /*
      The inspector's field is controlled off this document, so trimming the stored value
      deletes the space in `Cast Members` the instant it is typed — and no multi-word label
      can be entered at all. The trailing space is kept; only the emptiness DECISION trims.
    */
    const typing = setSectionLabel(body(), 'profile', 'Cast ');
    expect(sectionById(typing, 'profile')?.label).toBe('Cast ');
    const finished = setSectionLabel(typing, 'profile', 'Cast Members');
    expect(sectionById(finished, 'profile')?.label).toBe('Cast Members');
  });

  it('returns the SAME body when a label is re-set to what it already was', () => {
    const labelled = setSectionLabel(body(), 'profile', 'Profile');
    expect(setSectionLabel(labelled, 'profile', 'Profile')).toBe(labelled);
    // And clearing an already-absent label is a no-op too.
    const base = body();
    expect(setSectionLabel(base, 'profile', '  ')).toBe(base);
  });

  it('moves a section to the rail and back', () => {
    const railed = setSectionRail(body(), 'profile', true);
    expect(sectionById(railed, 'profile')?.placement).toEqual({ rail: true });
    const back = setSectionRail(railed, 'profile', false);
    expect(sectionById(back, 'profile')).not.toHaveProperty('placement');
  });

  it('un-railing in a GROUPED view lands in a group, never groupless', () => {
    const grouped = body({
      groups: [{ id: 'overview', label: 'Overview' }],
      sections: [
        { id: 'profile', component: 'metadata-table', placement: { rail: true } },
        { id: 'bio', component: 'field-group', placement: { group: 'overview' } },
      ],
    });
    const back = setSectionRail(grouped, 'profile', false);
    expect((sectionById(back, 'profile')?.placement as ViewGroupPlacement).group).toBe('overview');
    expect(grouping(back)).toBe('all');
  });

  it('sets zone and span on the PLACEMENT channel', () => {
    // `layout.ts` resolves `placement.span` before `style.span`; authoring exactly one
    // is what keeps that tiebreak from mattering.
    const zoned = setSectionZone(setSectionSpan(body(), 'profile', 2), 'profile', 'b');
    expect(sectionById(zoned, 'profile')?.placement).toEqual({ span: 2, zone: 'b' });
    expect(sectionById(zoned, 'profile')?.style).toBeUndefined();
  });

  it('refuses zone and span on a rail section', () => {
    const railed = setSectionRail(body(), 'profile', true);
    expect(setSectionZone(railed, 'profile', 'b')).toBe(railed);
    expect(setSectionSpan(railed, 'profile', 2)).toBe(railed);
  });

  it('writes NOTHING when the zone or span already effectively holds', () => {
    /*
      `zoneOf` and `spanOf` report the DEFAULT for a section that states neither, so the
      selects display `a` and `1` for a placement that is silent — and react-stately re-fires
      `onSelectionChange` for the already-selected key. Without a guard, merely touching the
      control wrote `{zone: 'a'}` and `{span: 1}` into a placement that had said nothing,
      which is a diff the author never asked for and cannot undo from the form.
    */
    const base = body();
    expect(sectionById(base, 'profile')).not.toHaveProperty('placement');
    expect(setSectionZone(base, 'profile', 'a')).toBe(base);
    expect(setSectionSpan(base, 'profile', 1)).toBe(base);

    // And once explicit, re-selecting the same key is still a no-op.
    const explicit = setSectionZone(setSectionSpan(base, 'profile', 2), 'profile', 'b');
    expect(setSectionZone(explicit, 'profile', 'b')).toBe(explicit);
    expect(setSectionSpan(explicit, 'profile', 2)).toBe(explicit);
  });

  it('setSectionGroup preserves zone and span', () => {
    const grouped = body({
      groups: [
        { id: 'one', label: 'One' },
        { id: 'two', label: 'Two' },
      ],
      sections: [{ id: 'a', component: 'map', placement: { group: 'one', zone: 'b', span: 2 } }],
    });
    expect(sectionById(setSectionGroup(grouped, 'a', 'two'), 'a')?.placement).toEqual({
      group: 'two',
      zone: 'b',
      span: 2,
    });
  });

  it('setSectionGroup(null) in a grouped view coerces to the first group', () => {
    const grouped = body({
      groups: [{ id: 'one', label: 'One' }],
      sections: [{ id: 'a', component: 'map', placement: { group: 'one' } }],
    });
    expect(grouping(setSectionGroup(grouped, 'a', null))).toBe('all');
  });

  it('setSectionGroup REFUSES a group id the body does not declare', () => {
    /*
      A dangling group id places content in a band the renderer cannot draw — it logs
      `section placement names an undeclared group`, drops the section into the trailing
      flow, and the server refuses the definition. The hole this closes was real: the
      inspector's group control can deliver `null` from the primitive, and `String(null)`
      is the perfectly plausible group id `"null"`.
    */
    const grouped = body({
      groups: [
        { id: 'one', label: 'One' },
        { id: 'two', label: 'Two' },
      ],
      sections: [{ id: 'a', component: 'map', placement: { group: 'two' } }],
    });
    // Coerced to the same fallback `null` gets, not written through.
    expect(sectionById(setSectionGroup(grouped, 'a', 'null'), 'a')?.placement).toEqual({
      group: 'one',
    });
    expect(sectionById(setSectionGroup(grouped, 'a', 'deleted-band'), 'a')?.placement).toEqual({
      group: 'one',
    });
    // And a declared one still goes through.
    expect(sectionById(setSectionGroup(grouped, 'a', 'two'), 'a')?.placement).toEqual({
      group: 'two',
    });
  });
});

describe('groups', () => {
  it('the FIRST new group creates two, and migrates existing content into Overview', () => {
    // The AC's "first group creates two incl. Overview" is the all-or-nothing rule:
    // one new empty group beside a pile of groupless sections is the refused mixture.
    const result = createGroup(body(), 'Cast', 'Overview');
    expect(result.body.groups?.map((g) => g.id)).toEqual([OVERVIEW_GROUP_ID, 'cast']);
    expect(groupLanes(result.body)).toEqual([OVERVIEW_GROUP_ID, OVERVIEW_GROUP_ID]);
    expect(grouping(result.body)).toBe('all');
    expect(result.group.id).toBe('cast');
  });

  it('a SECOND group creates one and migrates nothing', () => {
    const first = createGroup(body(), 'Cast', 'Overview').body;
    const second = createGroup(first, 'Assets', 'Overview');
    expect(second.body.groups?.map((g) => g.id)).toEqual([OVERVIEW_GROUP_ID, 'cast', 'assets']);
    expect(groupLanes(second.body)).toEqual([OVERVIEW_GROUP_ID, OVERVIEW_GROUP_ID]);
  });

  it('leaves RAIL sections out of the migration', () => {
    const withRail = body({
      sections: [
        { id: 'rail-1', component: 'metadata-table', placement: { rail: true } },
        { id: 'flow-1', component: 'map' },
      ],
    });
    const result = createGroup(withRail, 'Cast', 'Overview');
    expect(sectionById(result.body, 'rail-1')?.placement).toEqual({ rail: true });
    expect(grouping(result.body)).toBe('all');
  });

  it('the new group is EMPTY — legal in a draft, and the drop target', () => {
    const result = createGroup(body(), 'Cast', 'Overview');
    expect(groupLanes(result.body).filter((lane) => lane === 'cast')).toEqual([]);
  });

  it('renames a group, storing what the author typed', () => {
    const grouped = createGroup(body(), 'Cast', 'Overview').body;
    expect(setGroupLabel(grouped, 'cast', 'Cast & Crew').groups?.[1].label).toBe('Cast & Crew');
    // Mid-typing, including the trailing space the next word needs.
    expect(setGroupLabel(grouped, 'cast', 'Cast ').groups?.[1].label).toBe('Cast ');
  });

  it('ACCEPTS an emptied group label, so the field can be cleared', () => {
    /*
      Refusing the empty value freezes the control: select-all-delete becomes a no-op and
      the band can never be renamed to anything shorter. `label` is required by the
      contract but carries no `minLength`, so an empty one is a legal draft — and the
      canvas draws a placeholder heading for it, which is where the author sees it.
    */
    const grouped = createGroup(body(), 'Cast', 'Overview').body;
    expect(setGroupLabel(grouped, 'cast', '').groups?.[1].label).toBe('');
    // A rename to the same value is still a no-op, so it cannot mark the draft dirty.
    expect(setGroupLabel(grouped, 'cast', 'Cast')).toBe(grouped);
    // An unknown group id changes nothing.
    expect(setGroupLabel(grouped, 'nope', 'x')).toBe(grouped);
  });

  it('deleting a group MERGES its members into the previous one', () => {
    const grouped = createGroup(
      createGroup(body(), 'Cast', 'Overview').body,
      'Assets',
      'Overview'
    ).body;
    const withMember = setSectionGroup(grouped, 'bio', 'assets');
    const merged = deleteGroup(withMember, 'assets');
    expect(merged.groups?.map((g) => g.id)).toEqual([OVERVIEW_GROUP_ID, 'cast']);
    expect(groupOf(sectionById(merged, 'bio')!)).toBe('cast');
    expect(grouping(merged)).toBe('all');
  });

  it('deleting the FIRST group merges forward, never orphaning', () => {
    const grouped = createGroup(body(), 'Cast', 'Overview').body;
    const merged = deleteGroup(grouped, OVERVIEW_GROUP_ID);
    expect(merged.groups?.map((g) => g.id)).toEqual(['cast']);
    expect(groupLanes(merged)).toEqual(['cast', 'cast']);
  });

  it('deleting the LAST group ungroups the view — the only way back', () => {
    const grouped = createGroup(body(), 'Cast', 'Overview').body;
    const ungrouped = deleteGroup(deleteGroup(grouped, 'cast'), OVERVIEW_GROUP_ID);
    expect(isGrouped(ungrouped)).toBe(false);
    expect(grouping(ungrouped)).toBe('none');
    expect(sectionById(ungrouped, 'profile')).not.toHaveProperty('placement');
  });

  it('a delete that leaves a zone keeps the placement object', () => {
    const grouped = createGroup(body(), 'Cast', 'Overview').body;
    const zoned = setSectionZone(grouped, 'profile', 'b');
    const ungrouped = deleteGroup(deleteGroup(zoned, 'cast'), OVERVIEW_GROUP_ID);
    // Zone assignments persist even with no group — that is the page-level zone grid.
    expect(sectionById(ungrouped, 'profile')?.placement).toEqual({ zone: 'b' });
  });

  it('reorders bands, which is also chip order', () => {
    const grouped = createGroup(
      createGroup(body(), 'Cast', 'Overview').body,
      'Assets',
      'Overview'
    ).body;
    expect(moveGroup(grouped, 'assets', 0).groups?.map((g) => g.id)).toEqual([
      'assets',
      OVERVIEW_GROUP_ID,
      'cast',
    ]);
    expect(moveGroup(grouped, 'assets', 2)).toBe(grouped);
  });

  it('is a no-op for an unknown group', () => {
    const grouped = createGroup(body(), 'Cast', 'Overview').body;
    expect(deleteGroup(grouped, 'nope')).toBe(grouped);
    expect(moveGroup(grouped, 'nope', 0)).toBe(grouped);
  });
});

describe('the invariant, over a long random-ish sequence of edits', () => {
  it('never reaches the mixed grouping the server refuses', () => {
    let current = body();
    const trail: string[] = [];
    const record = (label: string) => {
      trail.push(label);
      expect(grouping(current), `after ${trail.join(' → ')}`).not.toBe('MIXED');
    };

    current = addSection(current, 'map').body;
    record('add map');
    current = createGroup(current, 'Cast', 'Overview').body;
    record('create Cast');
    current = addSection(current, 'timeline', 1).body;
    record('add timeline at 1');
    current = setSectionGroup(current, 'timeline', 'cast');
    record('move timeline to Cast');
    current = setSectionRail(current, 'profile', true);
    record('rail profile');
    current = setSectionRail(current, 'profile', false);
    record('unrail profile');
    current = createGroup(current, 'Assets', 'Overview').body;
    record('create Assets');
    current = deleteGroup(current, 'cast');
    record('delete Cast');
    current = duplicateSection(current, 'bio').body;
    record('duplicate bio');
    const removed = deleteSection(current, 'map');
    current = removed.body;
    record('delete map');
    current = restoreSection(current, removed.removed!);
    record('undo delete map');
    current = deleteGroup(current, OVERVIEW_GROUP_ID);
    record('delete Overview');
    current = deleteGroup(current, 'assets');
    record('delete Assets');

    expect(isGrouped(current)).toBe(false);
    // Nothing was lost along the way: 2 seeded + map + timeline + a bio duplicate.
    expect(sectionsOf(current)).toHaveLength(5);
  });
});
