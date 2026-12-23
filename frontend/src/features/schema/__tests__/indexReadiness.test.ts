/**
 * The join of a block's flagged paths with the indexes service's reconcile record, and the
 * rule that keeps the screen refreshing.
 */
import { describe, expect, it } from 'vitest';

import { anyPending, fieldIndexStates } from '../indexReadiness';
import type { ContentPathReadiness } from '../types';

const FLAG = { fieldId: 'f', type: 'string', searchable: true, filterable: false, sortable: false };
const BLOCK = {
  namespace: 'custom.rights',
  revision: 4,
  flaggedPaths: { 'custom.rights.title': FLAG, 'custom.rights.region': FLAG },
};

function record(over: Partial<ContentPathReadiness>): ContentPathReadiness {
  return {
    family: 'assets',
    namespace: 'custom.rights',
    indexState: 'active',
    revision: 4,
    lastRunAt: '2026-12-01T00:00:00Z',
    paths: {},
    ...over,
  };
}

describe('fieldIndexStates', () => {
  it('reads nothing until the record is read', () => {
    expect(fieldIndexStates(BLOCK, undefined)).toBeUndefined();
  });

  it('draws applied, pending and failed from the recorded path states', () => {
    const states = fieldIndexStates(
      BLOCK,
      record({
        paths: {
          title: { state: 'applied' },
          region: { state: 'failed', reason: 'Limit of total fields' },
        },
      })
    );
    expect(states).toEqual({
      'custom.rights.title': { state: 'applied' },
      'custom.rights.region': { state: 'failed', reason: 'Limit of total fields' },
    });
    expect(
      fieldIndexStates(BLOCK, record({ paths: { title: { state: 'pending' } } }))?.[
        'custom.rights.title'
      ]
    ).toEqual({ state: 'pending' });
  });

  it('judges a field by every path under it, failure first', () => {
    const states = fieldIndexStates(
      BLOCK,
      record({
        paths: {
          title: { state: 'applied' },
          'title.keyword': { state: 'pending' },
          region: { state: 'applied' },
          'region.raw': { state: 'failed', reason: 'no room' },
        },
      })
    );
    expect(states?.['custom.rights.title']).toEqual({ state: 'pending' });
    expect(states?.['custom.rights.region']).toEqual({ state: 'failed', reason: 'no room' });
  });

  it('does not mistake a sibling that shares a prefix for the field', () => {
    const states = fieldIndexStates(
      BLOCK,
      record({ revision: 3, paths: { titles: { state: 'applied' } } })
    );
    expect(states?.['custom.rights.title']).toEqual({ state: 'pending' });
  });

  it('calls an unlisted path pending until a run has read the block revision', () => {
    expect(fieldIndexStates(BLOCK, record({ revision: 3 }))?.['custom.rights.title']).toEqual({
      state: 'pending',
    });
    expect(fieldIndexStates(BLOCK, record({ revision: null }))?.['custom.rights.title']).toEqual({
      state: 'pending',
    });
  });

  it('calls an unlisted path applied once a run has read the block revision', () => {
    expect(fieldIndexStates(BLOCK, record({ revision: 4 }))?.['custom.rights.title']).toEqual({
      state: 'applied',
    });
    expect(fieldIndexStates(BLOCK, record({ revision: 9 }))?.['custom.rights.region']).toEqual({
      state: 'applied',
    });
  });

  it('has no states for a block with no flagged field', () => {
    expect(fieldIndexStates({ ...BLOCK, flaggedPaths: {} }, record({}))).toEqual({});
  });
});

describe('anyPending', () => {
  it('keeps refreshing while a field is pending and stops when all are settled', () => {
    expect(anyPending({ a: { state: 'applied' }, b: { state: 'pending' } })).toBe(true);
    expect(anyPending({ a: { state: 'applied' }, b: { state: 'failed' } })).toBe(false);
    expect(anyPending({})).toBe(false);
    expect(anyPending(undefined)).toBe(false);
  });
});
