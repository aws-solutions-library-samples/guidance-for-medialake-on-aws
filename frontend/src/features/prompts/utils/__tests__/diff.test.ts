/**
 * prompt compare helpers — body for Monaco, structure for the grid.
 */
import { describe, it, expect } from 'vitest';
import { bodyToText, structureOf } from '../diff';
import type { ComparableContent } from '../../types';

const content = {
  category: 'vision',
  modalityIo: { input: ['text', 'image'], output: ['json'] },
  segments: [
    { segmentId: 'role', role: 'system', contentType: 'text', templateBody: 'You analyse images.' },
    { segmentId: 'image', role: 'user', contentType: 'image_reference', mediaUrl: '{{image_url}}' },
  ],
  slots: [
    { name: 'image_url', type: 'string', required: true },
    { name: 'extra_instructions', type: 'string', required: false, maxLength: 2000 },
  ],
  templateVariables: [{ name: 'brand', value: 'Acme' }],
  outputContract: { enforcementMode: 'native_structured_output' },
  invocationContext: {
    invocationMode: 'single_shot',
    historyPolicy: { kind: 'none', window: null },
    toolBindings: [],
    guardrailRef: null,
  },
} as unknown as ComparableContent;

describe('bodyToText', () => {
  it('renders each segment under a heading that names id, role and type', () => {
    const text = bodyToText(content);
    expect(text).toContain('### 1. role [system/text]');
    expect(text).toContain('You analyse images.');
    expect(text).toContain('### 2. image [user/image_reference]');
    expect(text).toContain('mediaUrl: {{image_url}}');
  });

  it('contains none of the structure — that is the grid’s job', () => {
    const text = bodyToText(content);
    expect(text).not.toContain('extra_instructions');
    expect(text).not.toContain('native_structured_output');
  });

  it('is empty for a prompt with no segments', () => {
    expect(bodyToText({ ...content, segments: [] })).toBe('');
  });
});

describe('structureOf', () => {
  it('keys slots and variables by name so a rename reads as remove + add', () => {
    const s = structureOf(content);
    expect(Object.keys(s.slots as object)).toEqual(['image_url', 'extra_instructions']);
    expect((s.templateVariables as Record<string, unknown>).brand).toEqual({
      name: 'brand',
      value: 'Acme',
    });
  });

  it('carries the facets and contract, and none of the segments', () => {
    const s = structureOf(content);
    expect(s.category).toBe('vision');
    expect(s.modalityIo).toEqual({ input: ['text', 'image'], output: ['json'] });
    expect(s.outputContract).toEqual({ enforcementMode: 'native_structured_output' });
    expect('segments' in s).toBe(false);
  });

  it('normalises absent parts to null rather than dropping the field', () => {
    const s = structureOf({ ...content, outputContract: null, category: undefined });
    expect(s.outputContract).toBeNull();
    expect(s.category).toBeNull();
  });
});
