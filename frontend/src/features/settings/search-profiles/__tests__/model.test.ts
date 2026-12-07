/**
 * The read/write rules for keyword bindings.
 *
 * These exist because the settings route went down for every user on a response the whole
 * test suite claimed was fine: the panel dereferenced
 * `retrievalPolicy.keyword.fieldBindings.length` while the API emitted bindings only on
 * `channels[].keywordFields`, and every fixture in the feature hand-wrote the key the
 * server did not send. So the cases below are deliberately the SHAPES A DEPLOY CAN
 * PRODUCE, not the shape the client would prefer.
 */

import { describe, expect, it } from 'vitest';

import {
  channelsWithKeywordSelection,
  hasVectorChannel,
  keywordBindingsOf,
  mixesEmbeddingSpaces,
  vectorChannelFromIndex,
  withVectorChannels,
  deriveSearchMode,
  semanticLanesExecutable,
} from '../model';
import type { SearchChannel, SearchProfile } from '../types';

const BINDING = { fieldId: 'fld-a-title', boost: 7.5, highlight: true, required: false };

function channel(overrides: Partial<SearchChannel> & { channelId: string }): SearchChannel {
  return {
    projection: 'asset',
    kind: 'lexical',
    keywordFields: [],
    namespaces: [],
    retrieveDepth: 100,
    routeAlias: null,
    indexId: null,
    embeddingSetId: null,
    modelId: null,
    modelVersion: null,
    dimensions: null,
    modalities: [],
    representationIds: [],
    ...overrides,
  };
}

/** Only the two members the helpers read, so a shape gap cannot hide behind a full fixture. */
function profile(channels: SearchChannel[], flattened?: (typeof BINDING)[]): SearchProfile {
  return {
    channels,
    retrievalPolicy: {
      searchMode: 'keyword',
      showSemanticToggle: false,
      keyword: { syntax: {}, ...(flattened ? { fieldBindings: flattened } : {}) },
    },
  } as unknown as SearchProfile;
}

describe('keywordBindingsOf', () => {
  it('reads the channels, which are the authority', () => {
    const p = profile([channel({ channelId: 'asset', keywordFields: [BINDING] })]);
    expect(keywordBindingsOf(p)).toEqual([BINDING]);
  });

  it('ignores keyword fields hung off a vector channel', () => {
    // A vector lane retrieves embeddings; a keyword field there would not be a text clause.
    const p = profile([
      channel({ channelId: 'video-visual', kind: 'vector', keywordFields: [BINDING] }),
    ]);
    expect(keywordBindingsOf(p)).toEqual([]);
  });

  it('flattens several lexical channels and dedupes by field id', () => {
    const p = profile([
      channel({ channelId: 'asset', keywordFields: [BINDING] }),
      channel({
        channelId: 'segment',
        projection: 'segment',
        keywordFields: [BINDING, { ...BINDING, fieldId: 'fld-s-transcript' }],
      }),
    ]);
    expect(keywordBindingsOf(p).map((b) => b.fieldId)).toEqual(['fld-a-title', 'fld-s-transcript']);
  });

  it('falls back to the flattened view when channels are absent', () => {
    // The rolling-deploy case in one direction: a Config old enough to omit channels.
    const p = { retrievalPolicy: { keyword: { fieldBindings: [BINDING] } } } as SearchProfile;
    expect(keywordBindingsOf(p)).toEqual([BINDING]);
  });

  it('answers zero — not a TypeError — when the response carries neither', () => {
    // THE REGRESSION. This exact response blanked the settings route via its error
    // boundary, and "Try Again" re-threw because the data had not changed.
    expect(keywordBindingsOf(profile([]))).toEqual([]);
    expect(keywordBindingsOf({} as SearchProfile)).toEqual([]);
    expect(keywordBindingsOf(undefined)).toEqual([]);
  });
});

describe('hasVectorChannel', () => {
  it('is true only when a vector lane is declared', () => {
    expect(hasVectorChannel(profile([channel({ channelId: 'a' })]))).toBe(false);
    expect(hasVectorChannel(profile([channel({ channelId: 'v', kind: 'vector' })]))).toBe(true);
    expect(hasVectorChannel(undefined)).toBe(false);
  });
});

describe('channelsWithKeywordSelection', () => {
  const projectionOf = (fieldId: string) => (fieldId.startsWith('fld-s-') ? 'segment' : 'asset');

  it('keeps a hand-tuned boost rather than recomputing it from position', () => {
    const p = profile([channel({ channelId: 'asset', keywordFields: [BINDING] })]);
    const out = channelsWithKeywordSelection({
      profile: p,
      selection: ['fld-a-title'],
      projectionOf,
    });
    expect(out[0].keywordFields).toEqual([BINDING]);
  });

  it('routes a field to the channel whose projection owns it', () => {
    const p = profile([channel({ channelId: 'asset', keywordFields: [BINDING] })]);
    const out = channelsWithKeywordSelection({
      profile: p,
      selection: ['fld-a-title', 'fld-s-transcript'],
      projectionOf,
    });
    // A binding on a lane whose index cannot resolve it is silently unsearchable, so the
    // segment field gets the segment projection's own channel.
    expect(out.map((c) => [c.projection, c.keywordFields?.map((b) => b.fieldId)])).toEqual([
      ['asset', ['fld-a-title']],
      ['segment', ['fld-s-transcript']],
    ]);
  });

  it('creates a lexical channel for a profile that has none', () => {
    // What a profile created through the editor needs: with no channel it has no keyword
    // field, and the publish gate correctly calls that `blocked`.
    const out = channelsWithKeywordSelection({
      profile: undefined,
      selection: ['fld-a-title'],
      projectionOf,
    });
    expect(out).toEqual([
      {
        channelId: 'asset',
        projection: 'asset',
        kind: 'lexical',
        keywordFields: [{ fieldId: 'fld-a-title', boost: 3, highlight: false, required: true }],
      },
    ]);
  });

  it('carries vector channels through untouched', () => {
    const vector = channel({
      channelId: 'video-visual',
      kind: 'vector',
      routeAlias: 'video-visual-current',
      dimensions: 1024,
    });
    const p = profile([channel({ channelId: 'asset', keywordFields: [BINDING] }), vector]);
    const out = channelsWithKeywordSelection({
      profile: p,
      selection: ['fld-a-title'],
      projectionOf,
    });
    expect(out.find((c) => c.kind === 'vector')).toMatchObject({
      channelId: 'video-visual',
      routeAlias: 'video-visual-current',
      dimensions: 1024,
    });
  });

  it('drops a field the catalog cannot place rather than guessing a lane', () => {
    const out = channelsWithKeywordSelection({
      profile: undefined,
      selection: ['fld-unknown'],
      projectionOf: () => null,
    });
    expect(out).toEqual([]);
  });

  it('removes a lexical channel left with no fields', () => {
    // Not a lane: a lexical channel with no keyword field answers every text query with
    // nothing, and publish reports it as blocked.
    const p = profile([channel({ channelId: 'asset', keywordFields: [BINDING] })]);
    expect(channelsWithKeywordSelection({ profile: p, selection: [], projectionOf })).toEqual([]);
  });
});

describe('semantic channels', () => {
  const m35 = {
    slug: 'video-visual-segment-m35',
    modality: 'video',
    representation: 'visual',
    embeddingSpace: 'marengo-3.5',
    geometry: { dimension: 512 },
    expectedModels: [{ modelId: 'marengo3.5', modelVersion: '3.5', providerId: 'twelvelabs' }],
  };

  it('takes the query model from the index, provider included', () => {
    expect(vectorChannelFromIndex(m35)).toMatchObject({
      channelId: 'vector-video-visual-segment-m35',
      kind: 'vector',
      projection: 'asset',
      routeAlias: 'video-visual-segment-m35',
      modelId: 'marengo3.5',
      modelVersion: '3.5',
      modelProviderId: 'twelvelabs',
      dimensions: 512,
      modalities: ['video'],
      representationIds: ['visual'],
    });
  });

  it('leaves the model unset when the index declares none, rather than guessing', () => {
    const channel = vectorChannelFromIndex({ ...m35, expectedModels: [] });
    expect(channel.modelId).toBeNull();
    expect(channel.modelProviderId).toBeNull();
  });

  it('replaces vector lanes and keeps lexical ones', () => {
    const lexical = {
      channelId: 'content',
      projection: 'content-search',
      kind: 'lexical' as const,
    };
    const oldVector = {
      channelId: 'video-visual',
      projection: 'asset',
      kind: 'vector' as const,
    };
    const next = vectorChannelFromIndex(m35);
    expect(withVectorChannels([lexical, oldVector], [next])).toEqual([lexical, next]);
  });

  it('detects a profile mixing embedding spaces', () => {
    expect(mixesEmbeddingSpaces(['marengo-3.0', 'marengo-3.0'])).toBe(false);
    expect(mixesEmbeddingSpaces(['marengo-3.0', 'marengo-3.5'])).toBe(true);
    expect(mixesEmbeddingSpaces([null, 'marengo-3.5'])).toBe(false);
  });
});

describe('deriveSearchMode / semanticLanesExecutable', () => {
  const lexical = {
    channelId: 'asset',
    projection: 'asset',
    kind: 'lexical' as const,
  };
  const m35 = {
    channelId: 'vector-m35',
    projection: 'asset',
    kind: 'vector' as const,
    routeAlias: 'video-visual-segment-m35',
    modelId: 'marengo3.5',
    modelProviderId: 'twelvelabs',
    dimensions: 512,
  };
  const kb = {
    channelId: 'knowledge-base',
    projection: 'asset',
    kind: 'provider' as const,
    providerId: 'sp-1',
  };

  it('mirrors the server: semantic beside lexical is hybrid, alone embedding, none keyword', () => {
    expect(deriveSearchMode([lexical])).toBe('keyword');
    expect(deriveSearchMode([lexical, m35])).toBe('hybrid');
    expect(deriveSearchMode([lexical, kb])).toBe('hybrid');
    expect(deriveSearchMode([m35, kb])).toBe('embedding');
  });

  it('needs every semantic lane runnable — an index lane with no query model is not', () => {
    expect(semanticLanesExecutable([lexical])).toBe(false);
    expect(semanticLanesExecutable([lexical, m35, kb])).toBe(true);
    expect(semanticLanesExecutable([m35, { ...kb, providerId: null }])).toBe(false);
    expect(semanticLanesExecutable([{ ...m35, modelId: null }, kb])).toBe(false);
  });
});
