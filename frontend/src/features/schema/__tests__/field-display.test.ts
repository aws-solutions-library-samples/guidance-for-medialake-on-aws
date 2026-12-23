import { describe, expect, it } from 'vitest';
import {
  displayGroups,
  displaySettings,
  draftEditorKey,
  moveField,
  patchFromGroups,
  setFieldJob,
  setFieldShow,
  showOfGroups,
} from '../domain';

const NAMES = ['a', 'b', 'c', 'd'];

describe('displaySettings', () => {
  it('reads the list with its jobs and the pick in the record’s own spelling', () => {
    expect(
      displaySettings({
        field_display: [
          { name: 'a', show: 'hidden', job: 'title' },
          { name: 'b', show: 'card', job: null },
        ],
        unnamed_keys: 'hidden',
      } as never)
    ).toEqual({
      fieldDisplay: [
        { name: 'a', show: 'hidden', job: 'title' },
        { name: 'b', show: 'card' },
      ],
      unnamedKeys: 'hidden',
    });
  });

  it('reads the camelCase spelling too', () => {
    expect(
      displaySettings({
        fieldDisplay: [{ name: 'a', show: 'more', job: 'confidence' }],
        unnamedKeys: 'hidden',
      } as never)
    ).toEqual({
      fieldDisplay: [{ name: 'a', show: 'more', job: 'confidence' }],
      unnamedKeys: 'hidden',
    });
  });

  it('reads a job outside the set as no job', () => {
    expect(
      displaySettings({ field_display: [{ name: 'a', show: 'card', job: 'bogus' }] } as never)
        .fieldDisplay
    ).toEqual([{ name: 'a', show: 'card' }]);
  });

  it('treats missing or null as the default', () => {
    const empty = { fieldDisplay: [], unnamedKeys: 'more' };
    expect(displaySettings({ field_display: null, unnamed_keys: null })).toEqual(empty);
    expect(displaySettings(undefined)).toEqual(empty);
  });
});

describe('displayGroups', () => {
  it('lists each state in display order, with unlisted names shown after the listed ones', () => {
    expect(
      displayGroups(NAMES, [
        { name: 'd', show: 'more' },
        { name: 'c', show: 'card' },
        { name: 'b', show: 'hidden' },
      ])
    ).toEqual({ shown: ['c', 'a'], more: ['d'], hidden: ['b'], jobs: {} });
  });

  it('ignores a stale name the version no longer carries', () => {
    expect(
      displayGroups(NAMES, [
        { name: 'gone', show: 'hidden' },
        { name: 'b', show: 'card' },
      ])
    ).toEqual({ shown: ['b', 'a', 'c', 'd'], more: [], hidden: [], jobs: {} });
  });

  it('carries each field’s job beside its group', () => {
    expect(
      displayGroups(NAMES, [
        { name: 'a', show: 'card', job: 'title' },
        { name: 'b', show: 'hidden', job: 'confidence' },
      ]).jobs
    ).toEqual({ a: 'title', b: 'confidence' });
  });
});

describe('setFieldShow', () => {
  const groups = { shown: ['a', 'b'], more: ['c'], hidden: ['d'], jobs: {} };

  it('moves the row to the end of its new group and sends the whole list', () => {
    expect(setFieldShow(groups, 'a', 'more')).toEqual({
      fieldDisplay: [
        { name: 'b', show: 'card' },
        { name: 'c', show: 'more' },
        { name: 'a', show: 'more' },
        { name: 'd', show: 'hidden' },
      ],
    });
    expect(setFieldShow(groups, 'a', 'hidden').fieldDisplay.map((e) => e.name)).toEqual([
      'b',
      'c',
      'd',
      'a',
    ]);
    expect(setFieldShow(groups, 'd', 'card').fieldDisplay).toEqual([
      { name: 'a', show: 'card' },
      { name: 'b', show: 'card' },
      { name: 'd', show: 'card' },
      { name: 'c', show: 'more' },
    ]);
  });

  it('reads which state a name is in', () => {
    expect(showOfGroups(groups, 'a')).toBe('card');
    expect(showOfGroups(groups, 'c')).toBe('more');
    expect(showOfGroups(groups, 'd')).toBe('hidden');
  });
});

describe('setFieldJob', () => {
  const groups = {
    shown: ['name', 'label'],
    more: ['score'],
    hidden: [],
    jobs: { name: 'title', score: 'confidence' } as const,
  };

  it('moves a held job: the other row clears in the same list', () => {
    expect(setFieldJob(groups, 'label', 'title').fieldDisplay).toEqual([
      { name: 'name', show: 'card' },
      { name: 'label', show: 'card', job: 'title' },
      { name: 'score', show: 'more', job: 'confidence' },
    ]);
  });

  it('clears a job with null and keeps the others', () => {
    expect(setFieldJob(groups, 'name', null).fieldDisplay).toEqual([
      { name: 'name', show: 'card' },
      { name: 'label', show: 'card' },
      { name: 'score', show: 'more', job: 'confidence' },
    ]);
  });

  it('replaces the job a field held before', () => {
    expect(setFieldJob(groups, 'name', 'subtitle').fieldDisplay[0]).toEqual({
      name: 'name',
      show: 'card',
      job: 'subtitle',
    });
  });

  it('keeps jobs when a row changes its display state', () => {
    expect(setFieldShow(groups, 'name', 'hidden').fieldDisplay).toContainEqual({
      name: 'name',
      show: 'hidden',
      job: 'title',
    });
  });
});

describe('moveField and patchFromGroups', () => {
  const groups = { shown: ['a', 'b', 'c'], more: ['d', 'e'], hidden: ['f'], jobs: {} };

  it('moves a row inside its own group and sends the whole list, hidden rows last', () => {
    expect(moveField(groups, 'shown', 2, 0).fieldDisplay.map((e) => e.name)).toEqual([
      'c',
      'a',
      'b',
      'd',
      'e',
      'f',
    ]);
    expect(moveField(groups, 'more', 0, 1).fieldDisplay).toEqual([
      { name: 'a', show: 'card' },
      { name: 'b', show: 'card' },
      { name: 'c', show: 'card' },
      { name: 'e', show: 'more' },
      { name: 'd', show: 'more' },
      { name: 'f', show: 'hidden' },
    ]);
  });

  it('keeps the list when the index is out of range', () => {
    expect(moveField(groups, 'shown', 9, 0)).toEqual(patchFromGroups(groups));
  });
});

describe('draftEditorKey', () => {
  const draft = { version: '1.1.0', fields: [{ fieldId: 'fld-a', name: 'a' }] };

  it('is the same for a draft read again with the same content', () => {
    // A display-settings save re-reads the draft. The editor must not start over for that:
    // it would drop unsaved draft edits and the focus of the row that was just moved.
    expect(draftEditorKey({ ...draft, fields: [...draft.fields] }, '1.0.0')).toBe(
      draftEditorKey(draft, '1.0.0')
    );
    expect(draftEditorKey(null, '1.0.0')).toBe(draftEditorKey(null, '1.0.0'));
  });

  it('changes when the draft content changes, appears, goes, or a publish moves live', () => {
    const base = draftEditorKey(draft, '1.0.0');
    expect(draftEditorKey({ ...draft, fields: [] }, '1.0.0')).not.toBe(base);
    expect(draftEditorKey(null, '1.0.0')).not.toBe(base);
    expect(draftEditorKey(draft, '1.1.0')).not.toBe(base);
    expect(draftEditorKey(null, undefined)).not.toBe(draftEditorKey(null, '1.0.0'));
  });
});
describe('draftEditorKey', () => {
  const draft = { version: '1.1.0', fields: [{ fieldId: 'fld-a', name: 'a' }] };

  it('is the same for a draft read again with the same content', () => {
    // A display-settings save re-reads the draft. The editor must not start over for that:
    // it would drop unsaved draft edits and the focus of the row that was just moved.
    expect(draftEditorKey({ ...draft, fields: [...draft.fields] }, '1.0.0')).toBe(
      draftEditorKey(draft, '1.0.0')
    );
    expect(draftEditorKey(null, '1.0.0')).toBe(draftEditorKey(null, '1.0.0'));
  });

  it('changes when the draft content changes, appears, goes, or a publish moves live', () => {
    const base = draftEditorKey(draft, '1.0.0');
    expect(draftEditorKey({ ...draft, fields: [] }, '1.0.0')).not.toBe(base);
    expect(draftEditorKey(null, '1.0.0')).not.toBe(base);
    expect(draftEditorKey(draft, '1.1.0')).not.toBe(base);
    expect(draftEditorKey(null, undefined)).not.toBe(draftEditorKey(null, '1.0.0'));
  });
});
