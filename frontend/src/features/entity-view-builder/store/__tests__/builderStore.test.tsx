/**
 * The builder session store.
 *
 * The rows that matter are the ones about NO-OPS: a gesture that changes nothing must
 * not mark the draft dirty, because a Save button lit by a cancelled drag teaches an
 * author that the indicator means nothing.
 */

import { beforeEach, describe, expect, it } from 'vitest';
import { renderHook } from '@testing-library/react';
import type { ViewDefinitionBody } from '@/features/entities/view-renderer';
import {
  deleteSection,
  moveSection,
  sectionsOf,
  setSectionLabel,
  setSectionZone,
} from '../../model/composition';
import { readFindings } from '../../model/findings';
import {
  DEVICE_WIDTHS,
  resetBuilderStore,
  useBuilderActions,
  useBuilderBody,
  useBuilderConfirmingDelete,
  useBuilderDevice,
  useBuilderDirty,
  useBuilderFindings,
  useBuilderRevision,
  useBuilderSelection,
} from '../builderStore';

/**
 * Read a selector hook's current value.
 *
 * Through `renderHook`, not by calling the hook: a zustand selector hook is a real hook
 * (`useSyncExternalStore`), so calling it outside React throws. Same shape as
 * `entitiesStore.sections.test.ts`, which reads fresh on every assertion because the
 * actions mutate the store rather than React state.
 */
function read<T>(hook: () => T): T {
  return renderHook(hook).result.current;
}

const BODY: ViewDefinitionBody = {
  schemaVersion: '1',
  entityTypeId: 'person',
  sections: [
    { id: 'a', component: 'map' },
    { id: 'b', component: 'help-block' },
  ],
} as ViewDefinitionBody;

beforeEach(() => {
  resetBuilderStore();
});

describe('load', () => {
  it('adopts the draft and starts clean', () => {
    read(useBuilderActions).load({ entityTypeId: 'person', body: BODY, revision: 4 });
    expect(read(useBuilderBody)).toBe(BODY);
    expect(read(useBuilderRevision)).toBe(4);
    expect(read(useBuilderDirty)).toBe(false);
    expect(read(useBuilderSelection)).toEqual({ kind: 'view' });
  });

  it('clears state from a previous type', () => {
    const actions = read(useBuilderActions);
    actions.load({ entityTypeId: 'person', body: BODY, revision: 1 });
    actions.select({ kind: 'section', sectionId: 'a' });
    actions.armDelete('a');
    actions.setFindings(
      readFindings({ errors: [{ code: 'X', field: 'sections.0', message: 'm' }] })
    );

    actions.load({ entityTypeId: 'location', body: BODY, revision: 9 });

    expect(read(useBuilderSelection)).toEqual({ kind: 'view' });
    expect(read(useBuilderConfirmingDelete)).toBeNull();
    expect(read(useBuilderFindings).blocking).toEqual([]);
  });
});

describe('dirty tracking', () => {
  beforeEach(() => {
    read(useBuilderActions).load({ entityTypeId: 'person', body: BODY, revision: 1 });
  });

  it('is dirty after a real edit', () => {
    read(useBuilderActions).setBody(moveSection(BODY, 'b', 0));
    expect(read(useBuilderDirty)).toBe(true);
  });

  it('is CLEAN again after an edit is reverted', () => {
    // A boolean flag set by every action could not tell this from an edit, and would
    // offer a save with nothing in it.
    const actions = read(useBuilderActions);
    actions.setBody(moveSection(BODY, 'b', 0));
    actions.setBody(moveSection(moveSection(BODY, 'b', 0), 'b', 1));
    expect(read(useBuilderDirty)).toBe(false);
  });

  it('a no-op edit never marks it dirty', () => {
    // `setSectionZone` on a rail-less section returns the same body identity, which is
    // what makes this hold — the guard and the pure functions are one mechanism.
    const railed = {
      ...BODY,
      sections: [{ id: 'a', component: 'map', placement: { rail: true as const } }],
    };
    read(useBuilderActions).load({ entityTypeId: 'person', body: railed, revision: 1 });
    read(useBuilderActions).setBody(setSectionZone(railed, 'a', 'b'));
    expect(read(useBuilderDirty)).toBe(false);
    expect(read(useBuilderBody)).toBe(railed);
  });

  it('markSaved makes the current body the new baseline', () => {
    const actions = read(useBuilderActions);
    const moved = moveSection(BODY, 'b', 0);
    actions.setBody(moved);
    expect(read(useBuilderDirty)).toBe(true);

    actions.markSaved({ body: moved, revision: 2, sent: moved });
    expect(read(useBuilderDirty)).toBe(false);
    expect(read(useBuilderRevision)).toBe(2);
  });

  it('markSaved KEEPS an edit made while the save was in flight', () => {
    const actions = read(useBuilderActions);
    const sent = moveSection(BODY, 'b', 0);
    actions.setBody(sent);

    // The author keeps working while the PUT is open.
    const later = setSectionLabel(sent, 'a', 'Renamed mid-flight');
    actions.setBody(later);
    expect(later).not.toBe(sent);

    // The answer lands, echoing what was SENT — not what is on screen now.
    actions.markSaved({ body: sent, revision: 2, sent });

    expect(read(useBuilderBody)).toBe(later);
    // Still dirty, because the later edit genuinely is unsaved. Reporting clean here is
    // what would make the loss invisible.
    expect(read(useBuilderDirty)).toBe(true);
    expect(read(useBuilderRevision)).toBe(2);
  });

  it('markSaved adopts the server echo when nothing changed in flight', () => {
    const actions = read(useBuilderActions);
    const sent = moveSection(BODY, 'b', 0);
    actions.setBody(sent);

    // A normalised echo: same document, different identity, one key filled in.
    const echo = { ...sent, arrangement: 'rail' as const };
    actions.markSaved({ body: echo, revision: 3, sent });

    expect(read(useBuilderBody)).toBe(echo);
    expect(read(useBuilderDirty)).toBe(false);
  });
});

describe('selection', () => {
  beforeEach(() => {
    read(useBuilderActions).load({ entityTypeId: 'person', body: BODY, revision: 1 });
  });

  it('selects sections, the header, a group and the view', () => {
    const actions = read(useBuilderActions);
    actions.select({ kind: 'section', sectionId: 'a' });
    expect(read(useBuilderSelection)).toEqual({ kind: 'section', sectionId: 'a' });
    actions.select({ kind: 'header' });
    expect(read(useBuilderSelection)).toEqual({ kind: 'header' });
    actions.select({ kind: 'group', groupId: 'g' });
    expect(read(useBuilderSelection)).toEqual({ kind: 'group', groupId: 'g' });
    actions.select({ kind: 'view' });
    expect(read(useBuilderSelection)).toEqual({ kind: 'view' });
  });

  it('CANCELS an armed delete when the selection moves', () => {
    // The confirm belongs to the section the author was pointing at. Leaving it armed
    // would put a live "Delete?" on a section they have navigated away from.
    const actions = read(useBuilderActions);
    actions.select({ kind: 'section', sectionId: 'a' });
    actions.armDelete('a');
    actions.select({ kind: 'section', sectionId: 'b' });
    expect(read(useBuilderConfirmingDelete)).toBeNull();
  });

  it('re-selecting the same thing is a no-op and keeps an armed delete', () => {
    const actions = read(useBuilderActions);
    actions.select({ kind: 'section', sectionId: 'a' });
    actions.armDelete('a');
    actions.select({ kind: 'section', sectionId: 'a' });
    expect(read(useBuilderConfirmingDelete)).toBe('a');
  });
});

describe('device frame', () => {
  it('defaults to desktop and switches', () => {
    expect(read(useBuilderDevice)).toBe('desktop');
    read(useBuilderActions).setDevice('phone');
    expect(read(useBuilderDevice)).toBe('phone');
  });

  it('offers the three authored widths', () => {
    expect(DEVICE_WIDTHS).toEqual({ desktop: 1060, tablet: 768, phone: 390 });
  });
});

describe('findings follow the sections they were issued against', () => {
  beforeEach(() => {
    read(useBuilderActions).load({ entityTypeId: 'person', body: BODY, revision: 1 });
  });

  it('holds the report the last write returned', () => {
    const report = readFindings({
      errors: [{ code: 'ENTITYVIEW-012', field: 'sections.0', rule: 'r', message: 'm' }],
      fieldSetResolved: false,
    });
    read(useBuilderActions).setFindings(report);
    expect(read(useBuilderFindings).blocking).toHaveLength(1);
    expect(read(useBuilderFindings).fieldSetResolved).toBe(false);
  });

  it('re-anchors a finding when an edit moves its section', () => {
    const actions = read(useBuilderActions);
    // The server flagged section index 1 — `b` — in the document it was sent.
    actions.setFindings(
      readFindings(
        { errors: [{ code: 'ENTITYVIEW-012', field: 'sections.1', rule: 'r', message: 'm' }] },
        sectionsOf(BODY).map((section) => section.id)
      )
    );
    expect(read(useBuilderFindings).blocking[0].anchor).toEqual({
      kind: 'section',
      sectionIndex: 1,
      path: 'sections.1',
    });

    // The author moves `b` to the top while fixing something else.
    actions.setBody(moveSection(BODY, 'b', 0));

    // The marker follows `b` to index 0 rather than staying on whatever is at 1 now.
    expect(read(useBuilderFindings).blocking[0].anchor).toEqual({
      kind: 'section',
      sectionIndex: 0,
      path: 'sections.1',
    });
  });

  it('demotes a finding to view level when its section is deleted', () => {
    const actions = read(useBuilderActions);
    actions.setFindings(
      readFindings(
        { errors: [{ code: 'ENTITYVIEW-012', field: 'sections.1', rule: 'r', message: 'm' }] },
        sectionsOf(BODY).map((section) => section.id)
      )
    );

    actions.setBody(deleteSection(BODY, 'b').body);

    // Not dropped: the server refused the document over this, and a refusal the author
    // cannot see is one they cannot answer.
    expect(read(useBuilderFindings).blocking[0].anchor).toEqual({
      kind: 'view',
      path: 'sections.1',
    });
  });
});
