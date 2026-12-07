/**
 * Blocks on the canvas: a selection becomes a block, a block becomes nodes.
 *
 * The round trip is what matters — save the shipped async trio as a block, drop
 * it onto a canvas that already has the originals, and the copy must read from
 * ITSELF, carry the block's provenance, and land where it was dropped.
 */

import { describe, it, expect } from 'vitest';
import { extractBlock, placeBlock } from '../blocks';
import type { Block } from '../../api/blockHooks';
import type { NodeSummary } from '../../api/nodeTypes';
import type { WorkflowNode } from '../connectionValidator';

const node = (
  id: string,
  nodeId: string,
  label: string,
  alias: string,
  x: number,
  fieldValues: Record<string, unknown>
): WorkflowNode =>
  ({
    id,
    type: 'aiNode',
    position: { x, y: 100 },
    data: {
      nodeId,
      version: '1.0.0',
      type: nodeId,
      label,
      alias,
      category: 'content_analysis',
      config: { label },
      fieldValues,
      status: 'idle',
    },
  }) as unknown as WorkflowNode;

const TRIO = [
  node('n1', 'align-words-submit', 'Align (submit)', 'align_submit', 300, {
    words: '{{nodes.transcribe.output.words}}',
  }),
  node('n2', 'wait-for-async-job', 'Wait', 'wait_align', 560, {
    job_id: '{{nodes.align_submit.output.job_id}}',
  }),
  node('n3', 'align-words', 'Align', 'align_words', 820, {
    job: '{{nodes.wait_align.output.job}}',
  }),
];
const OUTSIDE = node('n0', 'transcribe-speech', 'Transcribe', 'transcribe', 40, {});
const EDGES = [
  { id: 'e0', source: 'n0', sourceHandle: 'words', target: 'n1', targetHandle: 'words' },
  { id: 'e1', source: 'n1', sourceHandle: 'job', target: 'n2', targetHandle: 'job' },
  { id: 'e2', source: 'n2', sourceHandle: 'result', target: 'n3', targetHandle: 'job' },
];

const CATALOG: NodeSummary[] = ['align-words-submit', 'wait-for-async-job', 'align-words'].map(
  (nodeId) =>
    ({
      nodeId,
      title: nodeId,
      category: 'content_analysis',
      latestVersion: '1.0.0',
      connections: {
        inputs: [{ name: 'job', kinds: ['job'], label: 'Job' }],
        outputs: [{ name: 'job', kinds: ['job'], label: 'Job' }],
      },
    }) as unknown as NodeSummary
);

describe('extractBlock', () => {
  it('keeps only the selected nodes and the edges between them', () => {
    const req = extractBlock([OUTSIDE, ...TRIO], EDGES, ['n1', 'n2', 'n3'], {
      name: 'Async align',
    });
    expect(req.members.map((m) => m.alias)).toEqual(['align_submit', 'wait_align', 'align_words']);
    // e0 comes from outside the selection — not part of the block.
    expect(req.edges.map((e) => `${e.source}→${e.target}`)).toEqual(['n1→n2', 'n2→n3']);
    expect(req.category).toBe('content_analysis');
  });

  it('carries positions as they are; the API re-bases', () => {
    const req = extractBlock(TRIO, EDGES, ['n1', 'n2'], { name: 'x' });
    expect(req.members[0].position).toEqual({ x: 300, y: 100 });
  });

  it('records the alias a node is actually known by', () => {
    const unpinned = { ...TRIO[0], data: { ...TRIO[0].data, alias: undefined } } as WorkflowNode;
    const req = extractBlock([unpinned], [], ['n1'], { name: 'x' });
    expect(req.members[0].alias).toBe('align_submit');
  });
});

describe('placeBlock', () => {
  const saved: Block = {
    blockId: 'async-align-abc12345',
    name: 'Async align',
    description: '',
    icon: 'boxes',
    origin: 'tenant',
    ownerTenantId: 't',
    tags: [],
    category: 'content_analysis',
    // Re-based, as the API stores them.
    members: extractBlock(TRIO, EDGES, ['n1', 'n2', 'n3'], { name: 'Async align' }).members.map(
      (m) => ({ ...m, position: { x: m.position.x - 300, y: 0 } })
    ),
    edges: [
      { source: 'n1', sourceHandle: 'job', target: 'n2', targetHandle: 'job' },
      { source: 'n2', sourceHandle: 'result', target: 'n3', targetHandle: 'job' },
    ],
    inputs: [],
    outputs: [],
    presets: [],
    revision: 0,
    version: '1.0.0',
    deprecated: false,
    deleted: false,
    deletedAt: null,
    createdBy: 'u',
    createdAt: '',
    updatedAt: '',
  };

  it('lands at the drop point with the relative layout intact', () => {
    let i = 0;
    const { nodes } = placeBlock(saved, {
      at: { x: 1000, y: 500 },
      catalog: CATALOG,
      existing: [],
      newId: () => `id${i++}`,
    });
    expect(nodes.map((n) => n.position)).toEqual([
      { x: 1000, y: 500 },
      { x: 1260, y: 500 },
      { x: 1520, y: 500 },
    ]);
  });

  it('dropped beside the originals, the copy reads from ITSELF', () => {
    const { nodes, edges } = placeBlock(saved, {
      at: { x: 0, y: 900 },
      catalog: CATALOG,
      existing: [OUTSIDE, ...TRIO],
    });
    expect(nodes.map((n) => n.data.alias)).toEqual([
      'align_submit_2',
      'wait_align_2',
      'align_words_2',
    ]);
    expect((nodes[1].data.fieldValues as Record<string, unknown>).job_id).toBe(
      '{{nodes.align_submit_2.output.job_id}}'
    );
    // The external reference is untouched: `transcribe` is on the canvas, and the
    // block legitimately reads it.
    expect((nodes[0].data.fieldValues as Record<string, unknown>).words).toBe(
      '{{nodes.transcribe.output.words}}'
    );
    expect(edges).toHaveLength(2);
    expect(edges[0].source).toBe(nodes[0].id);
    expect(edges[0].target).toBe(nodes[1].id);
  });

  it('every member carries the block provenance and one shared instance id', () => {
    const { nodes, blockInstanceId } = placeBlock(saved, {
      at: { x: 0, y: 0 },
      catalog: CATALOG,
      existing: [],
    });
    for (const n of nodes) {
      expect(n.data.sourceBlockId).toBe('async-align-abc12345');
      expect(n.data.sourceBlockVersion).toBe('1.0.0');
      expect(n.data.blockInstanceId).toBe(blockInstanceId);
    }
  });

  it('builds each member the way a palette drop does, so it has handles', () => {
    const { nodes } = placeBlock(saved, { at: { x: 0, y: 0 }, catalog: CATALOG, existing: [] });
    const config = nodes[0].data.config as { inputs: unknown[]; outputs: unknown[] };
    expect(config.inputs).toHaveLength(1);
    expect(config.outputs).toHaveLength(1);
  });
});
