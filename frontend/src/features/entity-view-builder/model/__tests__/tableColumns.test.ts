/**
 * The list operations behind the table columns editor. The claim under test in every case:
 * the list that comes back is one the contract accepts.
 */

import { describe, expect, it } from 'vitest';
import type { ViewTableColumn } from '@/features/entities/view-renderer';
import {
  MAX_COLUMN_FIELDS,
  MAX_COLUMN_LABEL,
  MAX_TABLE_COLUMNS,
  addColumn,
  columnName,
  columnsForEditing,
  entityCounterparts,
  moveColumn,
  profilePatchFor,
  removeColumn,
  setColumnFields,
  setColumnLabel,
} from '../tableColumns';
import { setRelationshipProfile } from '../composition';

const TYPE: ViewTableColumn = { source: 'type' };
const START: ViewTableColumn = { source: 'target', fields: ['startTime'], label: 'Start' };
const ROLE: ViewTableColumn = { source: 'edge', fields: ['role'] };

describe('columnsForEditing', () => {
  it('is the authored list when there is one', () => {
    expect(
      columnsForEditing({ relationshipType: 'r', tableColumns: [TYPE], edgeFields: ['role'] })
    ).toEqual([TYPE]);
  });

  it('is one edge column per edgeFields entry otherwise', () => {
    expect(columnsForEditing({ relationshipType: 'r', edgeFields: ['role', ' ', 'note'] })).toEqual(
      [
        { source: 'edge', fields: ['role'] },
        { source: 'edge', fields: ['note'] },
      ]
    );
  });

  it('is empty for an unbound section', () => {
    expect(columnsForEditing(undefined)).toEqual([]);
  });
});

describe('profilePatchFor', () => {
  it('stores the list and retires edgeFields, so the table has one list of columns', () => {
    expect(profilePatchFor([TYPE, ROLE])).toEqual({ tableColumns: [TYPE, ROLE], edgeFields: null });
  });

  it('clears the key for an empty list: the contract refuses an empty array', () => {
    expect(profilePatchFor([])).toEqual({ tableColumns: null, edgeFields: null });
  });

  it('round-trips through the profile setter', () => {
    const body = {
      schemaVersion: '1',
      entityTypeId: 'person',
      sections: [
        {
          id: 't',
          component: 'relationship-table',
          relationshipProfile: { relationshipType: 'r', edgeFields: ['role'] },
        },
      ],
    } as never;

    const written = setRelationshipProfile(body, 't', profilePatchFor([TYPE, ROLE]));
    expect(written.sections?.[0].relationshipProfile).toEqual({
      relationshipType: 'r',
      tableColumns: [TYPE, ROLE],
    });
    const cleared = setRelationshipProfile(written, 't', profilePatchFor([]));
    expect(cleared.sections?.[0].relationshipProfile).toEqual({ relationshipType: 'r' });
  });
});

describe('addColumn', () => {
  it('appends', () => {
    expect(addColumn([TYPE], ROLE)).toEqual([TYPE, ROLE]);
  });

  it('refuses a second type or linked column', () => {
    expect(addColumn([TYPE], { source: 'type' })).toEqual([TYPE]);
    expect(addColumn([{ source: 'linked' }], { source: 'linked' })).toHaveLength(1);
  });

  it('allows the same field twice: two columns may read it differently', () => {
    expect(addColumn([ROLE], ROLE)).toHaveLength(2);
  });

  it('stops at the contract bound', () => {
    const full = Array.from({ length: MAX_TABLE_COLUMNS }, () => ROLE);

    expect(addColumn(full, START)).toHaveLength(MAX_TABLE_COLUMNS);
  });
});

describe('moveColumn and removeColumn', () => {
  it('swaps two neighbours and leaves the list alone at an edge', () => {
    expect(moveColumn([TYPE, START, ROLE], 0, 1)).toEqual([START, TYPE, ROLE]);
    expect(moveColumn([TYPE, START], 0, -1)).toEqual([TYPE, START]);
    expect(moveColumn([TYPE, START], 1, 2)).toEqual([TYPE, START]);
  });

  it('removes by position', () => {
    expect(removeColumn([TYPE, START, ROLE], 1)).toEqual([TYPE, ROLE]);
  });
});

describe('setColumnLabel', () => {
  it('sets a header and removes the key when it is blanked', () => {
    expect(setColumnLabel([ROLE], 0, 'Job')).toEqual([{ ...ROLE, label: 'Job' }]);
    expect(setColumnLabel([START], 0, '  ')).toEqual([{ source: 'target', fields: ['startTime'] }]);
  });

  it('cuts a header at the contract length', () => {
    const [column] = setColumnLabel([ROLE], 0, 'x'.repeat(MAX_COLUMN_LABEL + 5));

    expect(column.label).toHaveLength(MAX_COLUMN_LABEL);
  });
});

describe('setColumnFields', () => {
  it('replaces the list', () => {
    expect(setColumnFields([START], 0, 'fields', ['startTime', 'startAt'])).toEqual([
      { ...START, fields: ['startTime', 'startAt'] },
    ]);
  });

  it('writes the end fields of a length', () => {
    const length: ViewTableColumn = { source: 'length', fields: ['a'], endFields: ['b'] };

    expect(setColumnFields([length], 0, 'endFields', ['b', 'c'])[0].endFields).toEqual(['b', 'c']);
  });

  it('refuses to remove the last field, or to pass the bound', () => {
    expect(setColumnFields([START], 0, 'fields', [])).toEqual([START]);
    const tooMany = Array.from({ length: MAX_COLUMN_FIELDS + 1 }, (_, i) => `f${i}`);
    expect(setColumnFields([START], 0, 'fields', tooMany)).toEqual([START]);
  });
});

describe('columnName', () => {
  it('is the header, else the first field, else the source', () => {
    expect(columnName(START, 'Field')).toBe('Start');
    expect(columnName(ROLE, 'Field')).toBe('role');
    expect(columnName(TYPE, 'Type')).toBe('Type');
  });
});

describe('entityCounterparts', () => {
  it('leaves the asset out: an asset row has no entity fields to show', () => {
    expect(entityCounterparts(['asset', 'interview', 'story'])).toEqual(['interview', 'story']);
    expect(entityCounterparts(['asset'])).toEqual([]);
  });
});
