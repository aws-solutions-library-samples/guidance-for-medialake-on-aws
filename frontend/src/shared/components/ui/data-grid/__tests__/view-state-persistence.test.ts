import { afterEach, describe, expect, it } from 'vitest';
import {
  VIEW_STATE_VERSION,
  loadViewState,
  migrateViewState,
  saveViewState,
} from '../state/view-state-persistence';
import type { DataGridColumnDef } from '../types';

interface Row {
  name: string;
  age: number;
}

const columns: DataGridColumnDef<Row>[] = [
  { id: 'name', accessorKey: 'name', header: 'Name' },
  { id: 'age', accessorKey: 'age', header: 'Age' },
];

afterEach(() => localStorage.clear());

describe('migrateViewState', () => {
  it('returns null for null/garbage input', () => {
    expect(migrateViewState(null, VIEW_STATE_VERSION, columns)).toBeNull();
    expect(migrateViewState('nope', VIEW_STATE_VERSION, columns)).toBeNull();
    expect(migrateViewState(42, VIEW_STATE_VERSION, columns)).toBeNull();
  });

  it('clears on a stale/missing schemaVersion (clear-on-load)', () => {
    expect(migrateViewState({ schemaVersion: 0 }, VIEW_STATE_VERSION, columns)).toBeNull();
    expect(migrateViewState({ columnOrder: ['name'] }, VIEW_STATE_VERSION, columns)).toBeNull();
  });

  it('returns the persisted subset when the version matches', () => {
    expect(
      migrateViewState(
        {
          schemaVersion: VIEW_STATE_VERSION,
          columnOrder: ['age', 'name'],
          columnVisibility: { age: false },
        },
        VIEW_STATE_VERSION,
        columns
      )
    ).toEqual({
      columnOrder: ['age', 'name'],
      columnVisibility: { age: false },
    });
  });

  it('drops column ids that no longer exist (order + visibility)', () => {
    expect(
      migrateViewState(
        {
          schemaVersion: VIEW_STATE_VERSION,
          columnOrder: ['ghost', 'name'],
          columnVisibility: { ghost: true, age: false },
        },
        VIEW_STATE_VERSION,
        columns
      )
    ).toEqual({ columnOrder: ['name'], columnVisibility: { age: false } });
  });

  it('coerces a versioned-but-malformed blob without throwing', () => {
    expect(
      migrateViewState(
        {
          schemaVersion: VIEW_STATE_VERSION,
          columnOrder: 'not-an-array',
          columnVisibility: { name: 'yes', age: true },
        },
        VIEW_STATE_VERSION,
        columns
      )
    ).toEqual({ columnOrder: [], columnVisibility: { age: true } });
  });

  it('does not carry density through — it is chosen per grid in code, not stored', () => {
    // A stored density would be unreachable: there is no toggle to change it back.
    const out = migrateViewState(
      {
        schemaVersion: VIEW_STATE_VERSION,
        columnOrder: [],
        columnVisibility: {},
        density: 'comfortable',
      },
      VIEW_STATE_VERSION,
      columns
    );
    expect(out).not.toHaveProperty('density');
  });

  it('discards a v1 blob, whose shape recorded a density', () => {
    expect(
      migrateViewState(
        {
          schemaVersion: 1,
          columnOrder: ['name'],
          columnVisibility: {},
          density: 'comfortable',
        },
        VIEW_STATE_VERSION,
        columns
      )
    ).toBeNull();
  });
});

describe('loadViewState / saveViewState', () => {
  it('round-trips through localStorage keyed by gridId', () => {
    saveViewState('grid-1', { columnOrder: ['age'], columnVisibility: {} });
    expect(loadViewState('grid-1', columns)).toEqual({
      columnOrder: ['age'],
      columnVisibility: {},
    });
  });

  it('isolates by gridId and returns null when absent', () => {
    saveViewState('grid-1', { columnOrder: ['age'], columnVisibility: {} });
    expect(loadViewState('grid-2', columns)).toBeNull();
  });

  it('returns null (not throw) on corrupt stored JSON', () => {
    localStorage.setItem('mlake-grid-view:grid-1', '{not json');
    expect(loadViewState('grid-1', columns)).toBeNull();
  });
});
