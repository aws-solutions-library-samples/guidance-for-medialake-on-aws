/**
 * Pipeline Serializer Unit Tests
 *
 * Tests for serialization round-trip, alias generation,
 * and variable autocomplete logic.
 */

import { describe, it, expect } from 'vitest';
import {
  serializePipeline,
  deserializePipeline,
  generateAlias,
  ensureUniqueAlias,
  MAX_ALIAS_LENGTH,
  type StoreNode,
} from '../services/pipelineSerializer';
import type { Edge } from '@xyflow/react';

// Serialization Round-Trip Tests

describe('serializePipeline / deserializePipeline', () => {
  const sampleNodes: StoreNode[] = [
    {
      id: 'n_abc12345',
      type: 'aiNode',
      position: { x: 100, y: 200 },
      data: {
        type: 'media-ingest',
        label: 'Ingest Media',
        nodeType: 'media-ingest',
        alias: 'ingest_media',
        category: 'trigger',
        executionPattern: 'lambda',
        configuration: { bucket: 'my-bucket' },
        fieldValues: { format: 'mp4' },
      },
    },
    {
      id: 'n_def67890',
      type: 'aiNode',
      position: { x: 400, y: 200 },
      data: {
        type: 'transcode',
        label: 'Transcode',
        nodeType: 'transcode',
        alias: 'transcode',
        category: 'action',
        executionPattern: 'ecs_fargate',
      },
    },
  ];

  const sampleEdges: Edge[] = [
    {
      id: 'e_001',
      source: 'n_abc12345',
      target: 'n_def67890',
      sourceHandle: 'output',
      targetHandle: 'input',
      data: { dataType: 'video' },
    },
  ];

  it('round-trips nodes preserving identity fields', () => {
    const payload = serializePipeline(sampleNodes, sampleEdges, undefined, {
      name: 'Test Pipeline',
    });
    const result = deserializePipeline(payload.configuration);

    expect(result.nodes).toHaveLength(2);

    const first = result.nodes.find((n) => n.id === 'n_abc12345');
    expect(first).toBeDefined();
    expect(first!.data.nodeType).toBe('media-ingest');
    expect(first!.data.alias).toBe('ingest_media');
    expect(first!.data.category).toBe('trigger');
    expect(first!.data.executionPattern).toBe('lambda');
    expect(first!.position).toEqual({ x: 100, y: 200 });
  });

  it('round-trips edges preserving connections', () => {
    const payload = serializePipeline(sampleNodes, sampleEdges);
    const result = deserializePipeline(payload.configuration);

    expect(result.edges).toHaveLength(1);
    expect(result.edges[0].source).toBe('n_abc12345');
    expect(result.edges[0].target).toBe('n_def67890');
    expect(result.edges[0].id).toBe('e_001');
  });

  it('round-trips isPrimary so a Save cannot demote a multi-input primary edge', () => {
    // The defect this covers: `isPrimary` was in neither the type nor either half
    // of the serializer, so opening a pipeline and saving it rewrote EVERY edge as
    // non-primary. The ASL then ordered a node's `input_sources` by topology
    // alone, the middleware took `input_sources[0]` as `inputs.data`, and
    // merge-onscreen-names received the frames lane instead of the transcript —
    // its output carried no `items` and collect-entities failed downstream while
    // every earlier step reported success.
    const edges: Edge[] = [
      {
        id: 'e_primary',
        source: 'n_abc12345',
        target: 'n_def67890',
        sourceHandle: 'normalized',
        targetHandle: 'analysis',
        data: { dataType: 'any', isPrimary: true },
      },
      {
        id: 'e_secondary',
        source: 'n_abc12345',
        target: 'n_def67890',
        sourceHandle: 'frames',
        targetHandle: 'frames',
        data: { dataType: 'any', isPrimary: false },
      },
    ];

    const payload = serializePipeline(sampleNodes, edges);
    const primary = payload.configuration.edges.find((e) => e.id === 'e_primary');
    const secondary = payload.configuration.edges.find((e) => e.id === 'e_secondary');
    expect(primary!.isPrimary).toBe(true);
    expect(secondary!.isPrimary).toBe(false);

    // And back again: a second Save must not lose what the first one emitted.
    const reopened = deserializePipeline(payload.configuration);
    expect(reopened.edges.find((e) => e.id === 'e_primary')!.data!.isPrimary).toBe(true);
    expect(reopened.edges.find((e) => e.id === 'e_secondary')!.data!.isPrimary).toBe(false);

    const resaved = serializePipeline(sampleNodes, reopened.edges);
    expect(resaved.configuration.edges.find((e) => e.id === 'e_primary')!.isPrimary).toBe(true);
  });

  it('omits isPrimary when an edge never carried it', () => {
    // Absent stays absent: the backend defaults it, and inventing `false` here
    // would make every legacy edge look deliberately demoted.
    const payload = serializePipeline(sampleNodes, sampleEdges);
    expect(payload.configuration.edges[0].isPrimary).toBeUndefined();
    expect(deserializePipeline(payload.configuration).edges[0].data?.isPrimary).toBeUndefined();
  });

  it('preserves metadata name and description', () => {
    const payload = serializePipeline(sampleNodes, sampleEdges, undefined, {
      name: 'My Pipeline',
      description: 'A test pipeline',
    });

    expect(payload.name).toBe('My Pipeline');
    expect(payload.description).toBe('A test pipeline');
  });

  it('defaults name to Untitled Pipeline when no metadata', () => {
    const payload = serializePipeline([], []);
    expect(payload.name).toBe('Untitled Pipeline');
  });

  it('handles empty nodes and edges', () => {
    const payload = serializePipeline([], []);
    const result = deserializePipeline(payload.configuration);

    expect(result.nodes).toHaveLength(0);
    expect(result.edges).toHaveLength(0);
  });
});

// Alias Generation Tests

describe('generateAlias', () => {
  it('converts title to lowercase with underscores', () => {
    expect(generateAlias('Media Ingest')).toBe('media_ingest');
  });

  it('removes special characters', () => {
    expect(generateAlias('AI Model (v2)')).toBe('ai_model_v2');
  });

  it('truncates to 32 characters', () => {
    const longTitle = 'A'.repeat(50);
    expect(generateAlias(longTitle).length).toBeLessThanOrEqual(32);
  });

  it('returns "node" for empty/whitespace-only input', () => {
    expect(generateAlias('   ')).toBe('node');
    expect(generateAlias('!!!')).toBe('node');
  });

  it('collapses multiple underscores', () => {
    expect(generateAlias('hello   world')).toBe('hello_world');
  });
});

describe('ensureUniqueAlias', () => {
  it('never exceeds the 32-character limit the backend enforces (PIPE_023)', () => {
    const base = 'a'.repeat(32);
    const second = ensureUniqueAlias(base, [base]);
    expect(second).toBe(`${'a'.repeat(30)}_2`);
    const taken = [base, ...[2, 3, 4, 5, 6, 7, 8, 9].map((n) => `${'a'.repeat(30)}_${n}`)];
    const tenth = ensureUniqueAlias(base, taken);
    expect(tenth).toBe(`${'a'.repeat(29)}_10`);
    for (const alias of [second, tenth]) expect(alias).toMatch(/^[a-z0-9_]{1,32}$/);
  });

  it('returns alias unchanged when no conflict', () => {
    expect(ensureUniqueAlias('my_node', ['other_node'])).toBe('my_node');
  });

  it('appends _2 on first conflict', () => {
    expect(ensureUniqueAlias('my_node', ['my_node'])).toBe('my_node_2');
  });

  it('increments counter for multiple conflicts', () => {
    expect(ensureUniqueAlias('my_node', ['my_node', 'my_node_2', 'my_node_3'])).toBe('my_node_4');
  });

  it('handles empty existing aliases', () => {
    expect(ensureUniqueAlias('test', [])).toBe('test');
  });
});

describe('serializePipeline — generated aliases', () => {
  const node = (id: string, label: string, alias?: string) =>
    ({
      id,
      type: 'aiNode',
      position: { x: 0, y: 0 },
      data: { nodeType: 'prepare-video-embedding-segments', label, alias },
    }) as unknown as StoreNode;

  it('gives two instances of a long-titled node distinct aliases within 32 characters', () => {
    const payload = serializePipeline(
      [
        node('a', 'Prepare Video Embedding Segments'),
        node('b', 'Prepare Video Embedding Segments (2)'),
      ],
      []
    );
    const aliases = payload.configuration.nodes.map((n) => n.alias);
    expect(aliases).toEqual([
      'prepare_video_embedding_segments',
      'prepare_video_embedding_segmen_2',
    ]);
    for (const a of aliases) expect(a.length).toBeLessThanOrEqual(MAX_ALIAS_LENGTH);
  });

  it('keeps explicit aliases and avoids them when generating', () => {
    const payload = serializePipeline(
      [
        node('a', 'Other', 'prepare_video_embedding_segments'),
        node('b', 'Prepare Video Embedding Segments'),
      ],
      []
    );
    expect(payload.configuration.nodes.map((n) => n.alias)).toEqual([
      'prepare_video_embedding_segments',
      'prepare_video_embedding_segmen_2',
    ]);
  });
});

// Settings: the canvas edits none, so a Save must carry the pipeline's own back

describe('pipeline settings on save', () => {
  const read = {
    retryAttempts: 1,
    timeout: 25200,
    maxConcurrentExecutions: 10,
    // A GET returns these too; the request model (extra="forbid") refuses both.
    identity: null,
    autoStart: false,
  };

  it('round-trips the writable settings and drops the rest', () => {
    const { settings } = deserializePipeline({ nodes: [], edges: [], settings: read });
    const payload = serializePipeline([], [], settings);

    expect(payload.configuration.settings).toEqual({
      retryAttempts: 1,
      timeout: 25200,
      maxConcurrentExecutions: 10,
    });
  });

  it('keeps an unset deadline unset', () => {
    const payload = serializePipeline([], [], { retryAttempts: 3, timeout: null });

    expect(payload.configuration.settings).toEqual({ retryAttempts: 3, timeout: null });
  });

  it('sends no settings for a new pipeline, so the API applies its defaults', () => {
    expect(serializePipeline([], []).configuration.settings).toEqual({});
  });
});

describe('category', () => {
  it('saves the catalog category of a node added on the canvas', () => {
    // Found on a test deployment: data.category is unset on a dropped (or assistant-added) node, so a
    // trigger was saved as "flow" and every deployed pipeline showed "Redeploy to apply".
    const trigger = {
      id: 't1',
      type: 'aiNode',
      position: { x: 0, y: 0 },
      data: {
        nodeId: 'manual-trigger',
        version: '1.0.1',
        type: 'manual-trigger',
        label: 'Manual Trigger',
        config: { category: 'trigger' },
        fieldValues: {},
        status: 'idle',
      },
    };
    const payload = serializePipeline([trigger as never], [], undefined, { name: 'p' });
    expect(payload.configuration.nodes[0].category).toBe('trigger');
  });
});
