/**
 * Block provenance survives save → reload.
 *
 * The canvas groups nodes by `blockInstanceId`. The serializer did not carry it,
 * so a dropped block saved and reloaded as three ungrouped nodes — the feature
 * worked only until the first save. Pinned here through the same serialize →
 * deserialize path a real save and load take, and then through the grouping
 * model, because "the field round-trips" and "the block comes back" are two
 * different claims.
 */

import { describe, it, expect } from 'vitest';
import {
  serializePipeline,
  deserializePipeline,
  type StoreNode,
} from '../services/pipelineSerializer';
import { deriveBlockGroups, type GroupableNode } from '../utils/blockGrouping';

const member = (id: string, x: number): StoreNode => ({
  id,
  type: 'aiNode',
  position: { x, y: 100 },
  data: {
    type: 'wait-for-async-job',
    label: id,
    nodeType: 'wait-for-async-job',
    alias: id,
    category: 'flow',
    executionPattern: 'lambda',
    version: '1.0.0',
    fieldValues: {},
    sourceBlockId: 'async-align-words',
    sourceBlockVersion: '1.0.0',
    blockInstanceId: 'inst-1',
  },
});

const plain: StoreNode = {
  id: 'n_plain',
  type: 'aiNode',
  position: { x: 0, y: 0 },
  data: {
    type: 'send-email',
    label: 'Notify',
    nodeType: 'send-email',
    alias: 'notify',
    category: 'flow',
    executionPattern: 'lambda',
  },
};

describe('block provenance through the pipeline serializer', () => {
  it('serializes onto the API node config', () => {
    const apiNode = serializePipeline([member('a', 0)], []).configuration.nodes[0];
    expect(apiNode.blockInstanceId).toBe('inst-1');
    expect(apiNode.sourceBlockId).toBe('async-align-words');
    expect(apiNode.sourceBlockVersion).toBe('1.0.0');
  });

  it('omits the keys for a node no block placed, so its payload is unchanged', () => {
    const apiNode = serializePipeline([plain], []).configuration.nodes[0];
    expect('blockInstanceId' in apiNode).toBe(false);
    expect('sourceBlockId' in apiNode).toBe(false);
  });

  it('a saved block reloads AS A BLOCK', () => {
    const payload = serializePipeline([member('a', 0), member('b', 400), plain], []);
    const { nodes } = deserializePipeline(payload.configuration);

    const restored = nodes.find((n) => n.id === 'a')!;
    expect(restored.data.blockInstanceId).toBe('inst-1');
    expect(restored.data.sourceBlockId).toBe('async-align-words');

    const groups = deriveBlockGroups(nodes as unknown as GroupableNode[]);
    expect(groups).toHaveLength(1);
    expect(groups[0].memberIds.sort()).toEqual(['a', 'b']);
  });
});
