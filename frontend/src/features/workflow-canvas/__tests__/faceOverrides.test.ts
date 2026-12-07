/**
 * Per-instance face overrides (ComfyUI-style on-node widgets) — persistence.
 *
 * The override map decides which config fields ride on the node face for ONE
 * instance. It travels as the node field `faceOverrides`, which only
 * holds if it round-trips and never leaks into the user-editable field values.
 */

import { describe, it, expect } from 'vitest';
import {
  serializePipeline,
  deserializePipeline,
  type StoreNode,
} from '../services/pipelineSerializer';
import type { PipelineConfiguration } from '@/features/pipelines/types';

function node(overrides?: Record<string, boolean>): StoreNode {
  return {
    id: 'n1',
    type: 'aiNode',
    position: { x: 10, y: 20 },
    data: {
      nodeId: 's3-copy',
      version: '1.2.0',
      type: 's3-copy',
      nodeType: 's3-copy',
      label: 'Copy Poster',
      alias: 'copy_poster',
      fieldValues: { copy_mode: 'single' },
      ...(overrides ? { faceOverrides: overrides } : {}),
    },
  } as StoreNode;
}

describe('face overrides persistence', () => {
  it('serializes overrides as the node field, keys kept verbatim', () => {
    const payload = serializePipeline([node({ copy_mode: true })], []);
    const apiNode = payload.configuration.nodes[0];
    expect(apiNode.faceOverrides).toEqual({ copy_mode: true });
    expect(apiNode.configuration).not.toHaveProperty('__faceOverrides');
  });

  it('omits the field entirely when the instance has no overrides', () => {
    const payload = serializePipeline([node()], []);
    expect('faceOverrides' in payload.configuration.nodes[0]).toBe(false);
  });

  it('omits the field when the override map is empty (reset to defaults)', () => {
    const payload = serializePipeline([node({})], []);
    expect('faceOverrides' in payload.configuration.nodes[0]).toBe(false);
  });

  it('round-trips through save → load', () => {
    const overrides = { copy_mode: true, timeout_seconds: false };
    const payload = serializePipeline([node(overrides)], []);
    const { nodes } = deserializePipeline(
      payload.configuration as unknown as PipelineConfiguration
    );
    expect(nodes[0].data.faceOverrides).toEqual(overrides);
  });

  it('does not leak the internal key into user-editable field values', () => {
    const payload = serializePipeline([node({ copy_mode: true })], []);
    const { nodes } = deserializePipeline(
      payload.configuration as unknown as PipelineConfiguration
    );
    expect(nodes[0].data.fieldValues).not.toHaveProperty('__faceOverrides');
    expect(nodes[0].data.configuration).not.toHaveProperty('__faceOverrides');
    // The real field value still survives.
    expect(nodes[0].data.fieldValues).toMatchObject({ copy_mode: 'single' });
  });

  it('leaves faceOverrides undefined for a pipeline saved before the feature', () => {
    const legacy = {
      nodes: [
        {
          nodeType: 's3-copy',
          instanceId: 'n1',
          alias: 'copy_poster',
          category: 'flow',
          executionPattern: 'lambda',
          configuration: { copy_mode: 'single', label: 'Copy Poster' },
          position: { x: 0, y: 0 },
        },
      ],
      edges: [],
      settings: {},
    } as unknown as PipelineConfiguration;
    const { nodes } = deserializePipeline(legacy);
    expect(nodes[0].data.faceOverrides).toBeUndefined();
  });
});
