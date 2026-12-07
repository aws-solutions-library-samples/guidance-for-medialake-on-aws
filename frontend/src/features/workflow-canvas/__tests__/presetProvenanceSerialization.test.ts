/**
 * Preset provenance serialization round-trip.
 *
 * Provenance recorded on the store node survives serialize → API payload
 * → deserialize, and instances without provenance stay clean.
 */

import { describe, it, expect } from 'vitest';
import {
  serializePipeline,
  deserializePipeline,
  type StoreNode,
} from '../services/pipelineSerializer';

const nodeWithProvenance: StoreNode = {
  id: 'n_abc12345',
  type: 'aiNode',
  position: { x: 100, y: 200 },
  data: {
    type: 'mediaconvert-submit',
    label: 'Transcode',
    nodeType: 'mediaconvert-submit',
    alias: 'transcode',
    category: 'media_processing',
    executionPattern: 'lambda',
    version: '2.0.0',
    fieldValues: { codec: 'H264' },
    sourcePresetId: 'web-proxy-720p',
    sourcePresetVersion: '1.0.0',
    sourcePresetRevision: null,
    sourcePresetOrigin: 'system',
  },
};

const nodeWithoutProvenance: StoreNode = {
  id: 'n_def67890',
  type: 'aiNode',
  position: { x: 400, y: 200 },
  data: {
    type: 'send-email',
    label: 'Notify',
    nodeType: 'send-email',
    alias: 'notify',
    category: 'flow',
    executionPattern: 'lambda',
  },
};

describe('preset provenance through the pipeline serializer', () => {
  it('serializes provenance onto the API node config', () => {
    const payload = serializePipeline([nodeWithProvenance], []);
    const apiNode = payload.configuration.nodes[0];
    expect(apiNode.sourcePresetId).toBe('web-proxy-720p');
    expect(apiNode.sourcePresetVersion).toBe('1.0.0');
    expect(apiNode.sourcePresetOrigin).toBe('system');
    expect(apiNode.sourcePresetRevision).toBeUndefined();
  });

  it('omits provenance for instances without it', () => {
    const payload = serializePipeline([nodeWithoutProvenance], []);
    const apiNode = payload.configuration.nodes[0];
    expect(apiNode.sourcePresetId).toBeUndefined();
    expect(apiNode.sourcePresetOrigin).toBeUndefined();
  });

  it('round-trips provenance through deserialize', () => {
    const payload = serializePipeline([nodeWithProvenance, nodeWithoutProvenance], []);
    const { nodes } = deserializePipeline(payload.configuration);

    const restored = nodes.find((n) => n.id === 'n_abc12345');
    expect(restored?.data.sourcePresetId).toBe('web-proxy-720p');
    expect(restored?.data.sourcePresetVersion).toBe('1.0.0');
    expect(restored?.data.sourcePresetOrigin).toBe('system');

    const plain = nodes.find((n) => n.id === 'n_def67890');
    expect(plain?.data.sourcePresetId).toBeUndefined();
  });

  it('round-trips tenant revision provenance', () => {
    const tenantNode: StoreNode = {
      ...nodeWithProvenance,
      data: {
        ...nodeWithProvenance.data,
        sourcePresetId: 'my-preset',
        sourcePresetVersion: null,
        sourcePresetRevision: 3,
        sourcePresetOrigin: 'tenant',
      },
    };
    const payload = serializePipeline([tenantNode], []);
    const { nodes } = deserializePipeline(payload.configuration);
    expect(nodes[0].data.sourcePresetRevision).toBe(3);
    expect(nodes[0].data.sourcePresetOrigin).toBe('tenant');
  });
});
