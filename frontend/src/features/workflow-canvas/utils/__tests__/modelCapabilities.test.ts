/**
 * modelCapabilities: the chosen model's surface applied to bound parameters.
 */

import { describe, expect, it } from 'vitest';
import type { NodeFieldDescriptor } from '../../api/nodeTypes';
import type { SelectableProviderModel } from '@/features/ai/models/types';
import { capabilityEffects, narrowOptions, pinnedModel, syncProblem } from '../modelCapabilities';

const t = (key: string, o?: Record<string, unknown>) => (o ? `${key}:${JSON.stringify(o)}` : key);

const MARENGO = {
  kind: 'providerModel',
  providerId: 'bedrock',
  providerModelId: 'twelvelabs.marengo-embed-3-0-v1:0',
  displayName: 'Marengo Embed 3.0',
  status: 'active',
  capabilities: ['embed'],
  embeddingCapabilities: {
    families: ['visual', 'audio'],
    defaultFamilies: ['visual', 'audio'],
    scopes: [],
    segmentationMethods: ['dynamic', 'fixed'],
    supportsFused: false,
    fixedDimension: 512,
  },
  syncModalities: ['text'],
} as unknown as SelectableProviderModel;

const NO_INLINE = {
  ...MARENGO,
  providerModelId: 'future-model',
  displayName: 'Future',
  syncModalities: [],
} as unknown as SelectableProviderModel;

const PINNED = {
  kind: 'providerModel',
  providerId: 'bedrock',
  providerModelId: MARENGO.providerModelId,
};

const PARAMS = [
  { name: 'model', type: 'model_reference', label: 'Model', required: true },
  {
    name: 'modality',
    type: 'select',
    label: 'Modality',
    required: true,
    options: [
      { value: 'text', label: 'Text' },
      { value: 'video', label: 'Video' },
    ],
  },
  {
    name: 'embeddingOptions',
    type: 'multiselect',
    label: 'Families',
    required: false,
    options: [
      { value: 'visual', label: 'Visual' },
      { value: 'audio', label: 'Audio' },
      { value: 'transcription', label: 'Transcription' },
    ],
    modelCapability: { field: 'model', key: 'families' },
  },
  {
    name: 'embeddingScopes',
    type: 'multiselect',
    label: 'Scopes',
    required: false,
    options: [{ value: 'clip', label: 'Clip' }],
    modelCapability: { field: 'model', key: 'scopes' },
  },
  {
    name: 'segmentationMethod',
    type: 'select',
    label: 'Segmentation',
    required: false,
    options: [
      { value: '', label: 'Model default' },
      { value: 'dynamic', label: 'Dynamic' },
      { value: 'shot', label: 'Shot' },
    ],
    modelCapability: { field: 'model', key: 'segmentationMethods' },
  },
  {
    name: 'fusedEmbedding',
    type: 'boolean',
    label: 'Fused',
    required: false,
    modelCapability: { field: 'model', key: 'supportsFused' },
  },
  {
    name: 'dimension',
    type: 'number',
    label: 'Dimension',
    required: false,
    modelCapability: { field: 'model', key: 'fixedDimension' },
  },
] as unknown as NodeFieldDescriptor[];

describe('pinnedModel', () => {
  it('finds a pinned provider model and ignores aliases and strings', () => {
    expect(pinnedModel(PINNED, [MARENGO])).toBe(MARENGO);
    expect(pinnedModel({ kind: 'alias', aliasId: 'x' }, [MARENGO])).toBeUndefined();
    expect(pinnedModel('bedrock/x', [MARENGO])).toBeUndefined();
  });
});

describe('capabilityEffects', () => {
  it('narrows list keys, and turns fixed or unoffered surfaces into facts', () => {
    const { facts, options } = capabilityEffects(PARAMS, { model: PINNED }, [MARENGO], t);
    expect([...options.get('embeddingOptions')!]).toEqual(['visual', 'audio']);
    expect(facts.get('embeddingScopes')!.reason).toContain('NOT_OFFERED_BY');
    expect(facts.get('fusedEmbedding')!.value).toBe('NODE_PANEL.FIELD.OFF');
    expect(facts.get('dimension')!.value).toBe('512');
    expect(facts.get('dimension')!.reason).toContain('Marengo Embed 3.0');
  });

  it('restricts nothing on an alias or an unknown model', () => {
    for (const model of [
      { kind: 'alias', aliasId: 'a' },
      { ...PINNED, providerModelId: 'nope' },
    ]) {
      const { facts, options } = capabilityEffects(PARAMS, { model }, [MARENGO], t);
      expect(facts.size + options.size).toBe(0);
    }
  });

  it('keeps an empty "Model default" option and the list identity while unchanged', () => {
    const { options } = capabilityEffects(PARAMS, { model: PINNED }, [MARENGO], t);
    const once = narrowOptions(PARAMS, options);
    const seg = once.find((p) => p.name === 'segmentationMethod') as {
      options: { value: string }[];
    };
    expect(seg.options.map((o) => o.value)).toEqual(['', 'dynamic']);
    expect(narrowOptions(PARAMS, options)).toBe(once);
  });
});

describe('syncProblem (the inline guard)', () => {
  const derived = new Map([['execution', { value: 'sync', shownUnder: 'modality' }]]);

  it('fires for a model whose syncModalities lacks the modality', () => {
    const pinnedNoInline = { ...PINNED, providerModelId: 'future-model' };
    const problem = syncProblem(
      PARAMS,
      { model: pinnedNoInline, modality: 'text' },
      derived,
      [NO_INLINE],
      t
    );
    expect(problem).toEqual({
      field: 'modality',
      message: 'NODE_PANEL.FIELD.SYNC_UNSUPPORTED:{"modality":"Text"}',
    });
  });

  it('is silent with today’s catalog, on a job, and on an alias', () => {
    expect(
      syncProblem(PARAMS, { model: PINNED, modality: 'text' }, derived, [MARENGO], t)
    ).toBeNull();
    const job = new Map([['execution', { value: 'async', shownUnder: 'modality' }]]);
    expect(
      syncProblem(PARAMS, { model: PINNED, modality: 'video' }, job, [NO_INLINE], t)
    ).toBeNull();
    expect(
      syncProblem(
        PARAMS,
        { model: { kind: 'alias', aliasId: 'a' }, modality: 'text' },
        derived,
        [NO_INLINE],
        t
      )
    ).toBeNull();
  });
});
