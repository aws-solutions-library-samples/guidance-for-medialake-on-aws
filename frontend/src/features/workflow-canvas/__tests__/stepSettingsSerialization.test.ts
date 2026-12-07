/**
 * Step settings travel as node fields: label, faceOverrides, retryPolicy,
 * compute and note, written by the serializer and read back by the deserializer.
 */

import { describe, expect, it } from 'vitest';
import type { PipelineConfiguration } from '@/features/pipelines/types';
import {
  deserializePipeline,
  serializePipeline,
  type StoreNode,
} from '../services/pipelineSerializer';

const node: StoreNode = {
  id: 'n_1',
  type: 'aiNode',
  position: { x: 0, y: 0 },
  data: {
    type: 'send-webhook',
    nodeType: 'send-webhook',
    label: 'Notify ops',
    alias: 'notify_ops',
    version: '1.0.1',
    fieldValues: { url: 'https://example.com', fail_on_error: true },
    faceOverrides: { fail_on_error: true },
    retryPolicy: { maxAttempts: 5 },
    compute: { type: 'lambda', timeoutSeconds: 120 },
    note: 'Owned by ops.',
  },
};

describe('step settings serialization', () => {
  it('writes the step settings as node fields and keeps them out of configuration', () => {
    const [apiNode] = serializePipeline([node], []).configuration.nodes;
    expect(apiNode).toMatchObject({
      label: 'Notify ops',
      faceOverrides: { fail_on_error: true },
      retryPolicy: { maxAttempts: 5 },
      compute: { type: 'lambda', timeoutSeconds: 120 },
      note: 'Owned by ops.',
    });
    expect(apiNode!.configuration).toEqual({ url: 'https://example.com', fail_on_error: true });
  });

  it('round-trips, a snake_case pin name included', () => {
    const payload = serializePipeline([node], []);
    const [loaded] = deserializePipeline(
      payload.configuration as unknown as PipelineConfiguration
    ).nodes;
    expect(loaded!.data).toMatchObject({
      label: 'Notify ops',
      faceOverrides: { fail_on_error: true },
      retryPolicy: { maxAttempts: 5 },
      compute: { type: 'lambda', timeoutSeconds: 120 },
      note: 'Owned by ops.',
    });
  });

  it('names a step on an older body by its alias, keeping configuration.label as a parameter', () => {
    const [loaded] = deserializePipeline({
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
    } as unknown as PipelineConfiguration).nodes;
    expect(loaded!.data.label).toBe('copy_poster');
    expect(loaded!.data.fieldValues).toEqual({ copy_mode: 'single', label: 'Copy Poster' });
  });
});
