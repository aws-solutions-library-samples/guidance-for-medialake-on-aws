/**
 * Cross-field constraint rules — the authoring-time half of a server-side rule.
 *
 * These pin the pairing the runtime refuses (inline embedding of non-text), and
 * just as importantly pin what must NOT be flagged: a combination the form cannot
 * judge is left to the server rather than guessed at here.
 */

import { describe, expect, it } from 'vitest';
import { CONSTRAINT_FIELDS, crossFieldConstraintErrors } from '../utils/nodeFieldConstraints';

describe('crossFieldConstraintErrors — inline embedding is text-only', () => {
  it('flags sync execution with a non-text modality', () => {
    for (const modality of ['image', 'audio', 'video']) {
      expect(crossFieldConstraintErrors({ execution: 'sync', modality })).toEqual({
        execution: 'FORM.SYNC_EMBEDDING_TEXT_ONLY',
      });
    }
  });

  it('reports against `execution`, the field whose default is correct', () => {
    const errors = crossFieldConstraintErrors({ execution: 'sync', modality: 'video' });
    // The author wants the modality they picked; the fix is to leave execution
    // on async, so that is where the message belongs.
    expect(Object.keys(errors)).toEqual(['execution']);
    expect(CONSTRAINT_FIELDS.has('execution')).toBe(true);
  });

  it('accepts sync with text', () => {
    expect(crossFieldConstraintErrors({ execution: 'sync', modality: 'text' })).toEqual({});
  });

  it('accepts async with every modality', () => {
    for (const modality of ['text', 'image', 'audio', 'video']) {
      expect(crossFieldConstraintErrors({ execution: 'async', modality })).toEqual({});
    }
  });

  it('stays silent when the pairing is not present', () => {
    // A node with neither field, or only one of them, must not be judged here.
    expect(crossFieldConstraintErrors({})).toEqual({});
    expect(crossFieldConstraintErrors({ execution: 'sync' })).toEqual({});
    expect(crossFieldConstraintErrors({ modality: 'video' })).toEqual({});
  });

  it('ignores non-string values instead of coercing them', () => {
    // Values arrive from a dynamic form; a number or null must not accidentally
    // satisfy or trip a rule.
    expect(crossFieldConstraintErrors({ execution: null, modality: 'video' })).toEqual({});
    expect(crossFieldConstraintErrors({ execution: 'sync', modality: 42 })).toEqual({});
  });
});
