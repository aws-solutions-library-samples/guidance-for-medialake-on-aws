/**
 * prompt compare helpers — body for the text diff, structure for the grid (prompts v3).
 */
import { describe, it, expect } from 'vitest';
import { bodyToText, structureOf } from '../diff';
import { emptyContent, type PromptContent } from '../../types';

const standard: PromptContent = {
  ...emptyContent('standard'),
  body: '{{role "system"}}You analyse images.{{role "user"}}{{media photo}} Describe it.',
  variables: [
    { name: 'photo', type: 'image', required: true, description: '', purpose: 'source' },
    { name: 'tone', type: 'text', required: false, description: 'Voice of the answer' },
  ],
  produces: 'json',
  output: { schema: { type: 'object' }, strict: false },
  recommended: {
    model: { alias: 'default-vision' },
    settings: { temperature: 0.2, maxTokens: null },
  },
};

const segmentation: PromptContent = {
  ...emptyContent('segmentation'),
  timeSource: 'transcript_cues',
  instructions: 'You log a news programme.',
  definitions: [
    {
      id: 'news_story',
      description: 'One story.',
      coverage: 'partition',
      timeRanges: [],
      referenceImages: [],
      fields: [{ name: 'headline', type: 'string', description: 'The headline' }],
      schemaBinding: null,
      fieldGuidance: {},
    },
  ],
};

describe('bodyToText', () => {
  it('is the body for a standard prompt and the instructions plus definitions for segmentation', () => {
    expect(bodyToText(standard)).toBe(standard.body);
    const text = bodyToText(segmentation);
    expect(text).toContain('You log a news programme.');
    expect(text).toContain('### news_story [partition]');
    expect(text).toContain('One story.');
  });

  it('contains none of the structure — that is the grid’s job', () => {
    expect(bodyToText(standard)).not.toContain('default-vision');
    expect(bodyToText(segmentation)).not.toContain('headline');
  });
});

describe('structureOf', () => {
  it('keys variables and fields by name and drops empty values', () => {
    const structure = structureOf(standard) as Record<string, Record<string, unknown>>;
    expect(Object.keys(structure.variables)).toEqual(['photo', 'tone']);
    expect(structure.variables.photo).toEqual({ type: 'image', required: true, purpose: 'source' });
    expect(structure.settings).toEqual({ temperature: 0.2 });
    expect(structure.recommendedModel).toEqual({ alias: 'default-vision' });
    expect(structure.output).toEqual({ schema: { type: 'object' }, strict: false });
    expect(structure).not.toHaveProperty('definitions');
  });

  it('carries the segmentation block only for a segmentation prompt', () => {
    const structure = structureOf(segmentation) as Record<string, Record<string, unknown>>;
    expect(structure.timeSource).toBe('transcript_cues');
    expect((structure.definitions.news_story as Record<string, unknown>).fields).toEqual({
      headline: { type: 'string', description: 'The headline' },
    });
  });
});
