import { describe, expect, it } from 'vitest';
import {
  declaredStateScopes,
  normalizeStateDocuments,
  stateDocuments,
  withStateDocuments,
} from '../nodeState';

describe('node state declaration helpers', () => {
  it('lists the declared scopes in display order', () => {
    expect(declaredStateScopes(null)).toEqual([]);
    expect(
      declaredStateScopes({
        trigger: { access: 'read' },
        pipeline: [{ slot: 'once', access: 'read_write' }],
        step: { access: 'read_write' },
      })
    ).toEqual(['pipeline', 'step', 'trigger']);
  });

  it('reads and normalizes the slot mapping', () => {
    expect(stateDocuments({ state_documents: { hour: 'hour-doc', bad: 3 } })).toEqual({
      hour: 'hour-doc',
    });
    expect(normalizeStateDocuments({ hour: ' hour ', names: 'shared-names', x: '' })).toEqual({
      names: 'shared-names',
    });
    expect(normalizeStateDocuments({ hour: 'hour' })).toBeUndefined();
  });

  it('replaces or removes state_documents in the saved values', () => {
    expect(withStateDocuments({ a: 1, state_documents: { x: 'y' } }, undefined)).toEqual({ a: 1 });
    expect(withStateDocuments({ a: 1 }, { once: 'dedupe' })).toEqual({
      a: 1,
      state_documents: { once: 'dedupe' },
    });
  });
});
