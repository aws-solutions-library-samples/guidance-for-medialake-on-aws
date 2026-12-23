/**
 * The relationship table's column model: which columns an authored profile yields, what
 * each cell is, and which columns say nothing on the loaded rows.
 */

import { describe, expect, it } from 'vitest';
import type { RelationshipSectionRow } from '../../api';
import {
  MAX_TABLE_COLUMNS,
  MAX_TARGET_FIELDS,
  classifyTableValue,
  columnDrawsTags,
  populatedTableColumns,
  tableCellOf,
  tableColumnsOf,
  targetFieldsOf,
} from '../relationships/tableColumns';
import type { ViewRelationshipProfile, ViewTableColumn } from '../types';

const humanize = (field: string) => `H(${field})`;

function profile(tableColumns?: unknown, edgeFields?: string[]): ViewRelationshipProfile {
  return {
    relationshipType: 'has-participant',
    ...(tableColumns === undefined ? {} : { tableColumns: tableColumns as ViewTableColumn[] }),
    ...(edgeFields === undefined ? {} : { edgeFields }),
  };
}

function row(
  overrides: {
    type?: string | null;
    fields?: Record<string, string | number | boolean> | null;
    metadata?: Record<string, unknown>;
  } = {}
): RelationshipSectionRow {
  return {
    relationshipId: 'rel-1',
    relationshipType: 'has-participant',
    direction: 'incoming',
    counterpart: {
      entityId: 'ent-c1',
      title: 'An interview',
      entityTypeId: overrides.type === undefined ? 'interview' : overrides.type,
      tombstone: false,
      fields: overrides.fields ?? null,
    },
    metadata: overrides.metadata ?? {},
  };
}

const column = (entry: ViewTableColumn) => tableColumnsOf(profile([entry]), humanize)[0];

describe('tableColumnsOf', () => {
  it('keeps the authored order and each column its own key', () => {
    const columns = tableColumnsOf(
      profile([
        { source: 'type' },
        { source: 'target', fields: ['startTime', 'startAt'], label: ' Start ' },
        { source: 'length', fields: ['startTime'], endFields: ['endTime'] },
        { source: 'edge', fields: ['role'] },
        { source: 'linked' },
      ]),
      humanize
    );

    expect(columns.map((c) => c.source)).toEqual(['type', 'target', 'length', 'edge', 'linked']);
    expect(columns[1]).toMatchObject({ fields: ['startTime', 'startAt'], label: 'Start' });
    expect(columns[2].endFields).toEqual(['endTime']);
    expect(new Set(columns.map((c) => c.key)).size).toBe(5);
  });

  it('falls back to one edge column per edgeFields entry when no columns are authored', () => {
    const columns = tableColumnsOf(profile(undefined, ['role', 'note']), humanize);

    expect(columns.map((c) => [c.source, c.fields])).toEqual([
      ['edge', ['role']],
      ['edge', ['note']],
    ]);
    // No "linked" column unless an author asks for one.
    expect(columns.some((c) => c.source === 'linked')).toBe(false);
  });

  it('prefers authored columns over edgeFields', () => {
    const columns = tableColumnsOf(profile([{ source: 'type' }], ['role']), humanize);

    expect(columns.map((c) => c.source)).toEqual(['type']);
  });

  it('skips an entry that is not a column rather than drawing an empty one', () => {
    const columns = tableColumnsOf(
      profile([
        null,
        'role',
        { source: 'poster' },
        { source: 'target' },
        { source: 'edge', fields: [' ', 7] },
        { source: 'length', fields: ['startTime'] },
        { source: 'edge', fields: ['role', 'role', ' role '] },
      ]),
      humanize
    );

    expect(columns).toHaveLength(1);
    expect(columns[0].fields).toEqual(['role']);
  });

  it('takes no fields on a type or linked column, whatever was stored', () => {
    const stored = { source: 'type', fields: ['name'], endFields: ['x'] } as ViewTableColumn;

    expect(column(stored)).toMatchObject({ fields: [], endFields: [] });
  });

  it('draws no more columns than the contract allows', () => {
    const many = Array.from({ length: 20 }, (_, i) => ({ source: 'edge', fields: [`f${i}`] }));

    expect(tableColumnsOf(profile(many), humanize)).toHaveLength(MAX_TABLE_COLUMNS);
  });

  it('is empty for an unbound section', () => {
    expect(tableColumnsOf(null, humanize)).toEqual([]);
  });
});

describe('targetFieldsOf', () => {
  it('names each target and length field once, and no edge field', () => {
    const columns = tableColumnsOf(
      profile([
        { source: 'target', fields: ['startTime', 'startAt'] },
        { source: 'length', fields: ['startTime'], endFields: ['endTime', 'endAt'] },
        { source: 'edge', fields: ['role'] },
        { source: 'type' },
      ]),
      humanize
    );

    expect(targetFieldsOf(columns)).toEqual(['startTime', 'startAt', 'endTime', 'endAt']);
  });

  it('stops at the route ceiling', () => {
    const columns = tableColumnsOf(
      profile(
        Array.from({ length: 12 }, (_, c) => ({
          source: 'target',
          fields: Array.from({ length: 6 }, (_, f) => `c${c}f${f}`),
        }))
      ),
      humanize
    );

    expect(targetFieldsOf(columns)).toHaveLength(MAX_TARGET_FIELDS);
  });
});

describe('classifyTableValue', () => {
  it.each([
    ['00:40:48.512', 2448.512],
    ['40:48', 2448],
    ['1:02:03', 3723],
  ])('reads %s as a position in a programme', (value, seconds) => {
    const cell = classifyTableValue(value);

    expect(cell.kind).toBe('timecode');
    expect(cell.seconds).toBeCloseTo(seconds, 3);
  });

  it('never reads a bare number as a position', () => {
    expect(classifyTableValue(4).kind).not.toBe('timecode');
    expect(classifyTableValue('4').kind).not.toBe('timecode');
  });

  it('leaves dates, tags and text to the edge classifier', () => {
    expect(classifyTableValue('2026-12-11T19:00:00Z').kind).toBe('date');
    expect(classifyTableValue('host').kind).toBe('tag');
    expect(classifyTableValue('partner and Democratic strategist').kind).toBe('text');
    expect(classifyTableValue(undefined).kind).toBe('absent');
  });
});

describe('tableCellOf', () => {
  it('shows the first field that has a value', () => {
    const start = column({ source: 'target', fields: ['startTime', 'startAt'] });

    expect(tableCellOf(row({ fields: { startAt: '2026-12-11T19:00:00Z' } }), start).kind).toBe(
      'date'
    );
    expect(
      tableCellOf(row({ fields: { startTime: '00:01:00', startAt: '2026-12-11' } }), start).kind
    ).toBe('timecode');
    expect(tableCellOf(row(), start).kind).toBe('absent');
  });

  it('reads an edge column from the link and a target column from the linked entity', () => {
    const edge = column({ source: 'edge', fields: ['role'] });
    const target = column({ source: 'target', fields: ['role'] });
    const linked = row({ metadata: { role: 'host' }, fields: { role: 'anchor' } });

    expect(tableCellOf(linked, edge).parts).toEqual(['host']);
    expect(tableCellOf(linked, target).parts).toEqual(['anchor']);
  });

  it('draws a number of the linked entity as text, not a pill', () => {
    const minutes = column({ source: 'target', fields: ['durationMinutes'] });

    expect(tableCellOf(row({ fields: { durationMinutes: 4 } }), minutes)).toEqual({
      kind: 'text',
      parts: ['4'],
    });
  });

  it('names the type, or nothing when the row has none', () => {
    const type = column({ source: 'type' });

    expect(tableCellOf(row(), type)).toEqual({ kind: 'type', parts: ['interview'] });
    expect(tableCellOf(row({ type: null }), type).kind).toBe('absent');
  });

  describe('length', () => {
    const length = column({
      source: 'length',
      fields: ['startTime', 'startAt'],
      endFields: ['endTime', 'endAt'],
    });

    it('is the time between two positions in a programme', () => {
      const cell = tableCellOf(
        row({ fields: { startTime: '00:40:48.512', endTime: '00:44:47.681' } }),
        length
      );

      expect(cell.kind).toBe('duration');
      expect(cell.seconds).toBeCloseTo(239.169, 3);
    });

    it('is the time between two instants', () => {
      const cell = tableCellOf(
        row({ fields: { startAt: '2026-12-11T19:00:00Z', endAt: '2026-12-11T21:05:00Z' } }),
        length
      );

      expect(cell).toMatchObject({ kind: 'duration', seconds: 7500 });
    });

    it.each([
      ['no end', { startTime: '00:01:00' }],
      ['an end before the start', { startTime: '00:02:00', endTime: '00:01:00' }],
      ['an end equal to the start', { startTime: '00:02:00', endTime: '00:02:00' }],
      ['a position and an instant', { startTime: '00:02:00', endAt: '2026-12-11T21:05:00Z' }],
      ['values that are not times', { startTime: 'soon', endTime: 'later' }],
    ])('is absent with %s', (_, fields) => {
      expect(tableCellOf(row({ fields }), length).kind).toBe('absent');
    });
  });
});

describe('populatedTableColumns', () => {
  const columns = tableColumnsOf(
    profile([
      { source: 'type' },
      { source: 'target', fields: ['startTime'] },
      { source: 'edge', fields: ['role'] },
      { source: 'linked' },
    ]),
    humanize
  );
  const sources = (rows: RelationshipSectionRow[], hideEmpty = true) =>
    populatedTableColumns(columns, rows, hideEmpty).map((c) => c.source);

  it('drops the type column while every loaded row is one type', () => {
    const rows = [row({ fields: { startTime: '00:01:00' } }), row({ metadata: { role: 'host' } })];

    expect(sources(rows)).toEqual(['target', 'edge', 'linked']);
  });

  it('keeps the type column once the rows mix types', () => {
    expect(sources([row(), row({ type: 'story' })])).toEqual(['type', 'linked']);
  });

  it('always keeps the linked column: every link has a maker', () => {
    expect(sources([row()])).toEqual(['linked']);
  });

  it('judges nothing with hideEmpty off, or with no rows', () => {
    expect(sources([row()], false)).toEqual(['type', 'target', 'edge', 'linked']);
    expect(sources([])).toEqual(['type', 'target', 'edge', 'linked']);
  });
});

describe('columnDrawsTags', () => {
  const role = column({ source: 'edge', fields: ['role'] });

  it('draws pills when every loaded value is short', () => {
    expect(
      columnDrawsTags(role, [row({ metadata: { role: 'host' } }), row({ metadata: {} })])
    ).toBe(true);
  });

  it('draws text once one loaded value is a sentence', () => {
    const rows = [
      row({ metadata: { role: 'host' } }),
      row({ metadata: { role: 'partner and Democratic strategist' } }),
    ];

    expect(columnDrawsTags(role, rows)).toBe(false);
  });

  it('is never pills on a column that is not a field', () => {
    expect(columnDrawsTags(column({ source: 'type' }), [row()])).toBe(false);
  });
});
