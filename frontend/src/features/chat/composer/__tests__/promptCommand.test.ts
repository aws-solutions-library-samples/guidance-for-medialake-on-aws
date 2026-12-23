/** The chat composer's prompt command rules. */
import { describe, it, expect } from 'vitest';
import type { PromptVariable } from '@/features/prompts/types';
import {
  buildPromptDirective,
  decideDefaultMode,
  parseSlashPrompt,
  prefillMediaVariables,
} from '../promptCommand';

const variable = (over: Partial<PromptVariable> & Pick<PromptVariable, 'name' | 'type'>) =>
  ({ required: true, description: '', ...over }) as PromptVariable;

describe('parseSlashPrompt', () => {
  it('matches the bare command and one with search words', () => {
    expect(parseSlashPrompt('/prompt')).toEqual({ query: '' });
    expect(parseSlashPrompt('  /prompt shot window ')).toEqual({ query: 'shot window' });
  });
  it('ignores other text', () => {
    expect(parseSlashPrompt('/prompts')).toBeNull();
    expect(parseSlashPrompt('use /prompt')).toBeNull();
    expect(parseSlashPrompt('hello')).toBeNull();
  });
});

describe('prefillMediaVariables', () => {
  const assets = [
    { assetId: 'v1', title: 'Clip', type: 'video' as const },
    { assetId: 'i1', title: 'Still 1', type: 'image' as const },
    { assetId: 'i2', title: 'Still 2', type: 'image' as const },
    { assetId: 'd1', title: 'Script', type: 'document' as const },
  ];

  it('fills each media variable from the conversation, each asset once', () => {
    const values = prefillMediaVariables(
      [
        variable({ name: 'frames', type: 'image', count: { min: 1, max: 3 } }),
        variable({ name: 'clip', type: 'video' }),
        variable({ name: 'script', type: 'file' }),
        variable({ name: 'topic', type: 'text' }),
      ],
      assets
    );
    expect(values).toEqual({
      frames: [
        { assetId: 'i1', title: 'Still 1' },
        { assetId: 'i2', title: 'Still 2' },
      ],
      clip: { assetId: 'v1', title: 'Clip' },
      script: { assetId: 'd1', title: 'Script' },
    });
  });

  it('leaves a variable unset when no asset matches', () => {
    expect(prefillMediaVariables([variable({ name: 'a', type: 'audio' })], assets)).toEqual({});
  });
});

describe('decideDefaultMode', () => {
  const standard = { promptType: 'standard' as const, produces: 'text' as const, output: null };

  it('applies a text prompt whose media is already in the conversation', () => {
    const content = { ...standard, variables: [variable({ name: 'clip', type: 'video' })] };
    expect(decideDefaultMode(content, { clip: { assetId: 'v1' } })).toEqual({ mode: 'apply' });
  });

  it('runs when a media variable has no asset yet', () => {
    const content = { ...standard, variables: [variable({ name: 'clip', type: 'video' })] };
    expect(decideDefaultMode(content, {})).toEqual({ mode: 'run', reason: 'media_missing' });
  });

  it('always runs segmentation and generation prompts', () => {
    expect(
      decideDefaultMode({ ...standard, promptType: 'segmentation', variables: [] }, {})
    ).toEqual({ mode: 'run', reason: 'segmentation' });
    expect(decideDefaultMode({ ...standard, produces: 'image', variables: [] }, {})).toEqual({
      mode: 'run',
      reason: 'produces_media',
    });
  });

  it('runs strict JSON and library prompts', () => {
    expect(
      decideDefaultMode(
        { ...standard, produces: 'json', output: { strict: true }, variables: [] },
        {}
      )
    ).toEqual({ mode: 'run', reason: 'strict_json' });
    expect(
      decideDefaultMode({ ...standard, variables: [variable({ name: 'v', type: 'voice' })] }, {})
    ).toEqual({ mode: 'run', reason: 'library' });
  });
});

describe('buildPromptDirective', () => {
  it('names the prompt, carries the variables as JSON and the forced model', () => {
    const text = buildPromptDirective({
      slug: 'shot-window-enrichment',
      version: '3.0.0',
      mode: 'run',
      model: 'default-vision',
      variables: { clip: { assetId: 'v1' } },
    });
    expect(text).toContain('`shot-window-enrichment` (version 3.0.0)');
    expect(text).toContain('"assetId": "v1"');
    expect(text).toContain('model `default-vision` with run_prompt');
  });

  it('asks for Apply with a Run fallback by default', () => {
    const text = buildPromptDirective({
      slug: 's',
      version: '1.0.0',
      mode: 'apply',
      variables: {},
    });
    expect(text).toContain('Apply it yourself with use_prompt');
  });
});
