/**
 * planAgentEdits: the assistant's canvas edits as a pure plan.
 *
 * Pinned here: each edit succeeds or fails on its own; nodes are found by id, batch ref
 * or a unique label; ports are settled only when one pairing fits; connections obey the
 * same rules as a manual connect; and new nodes are placed so a chain reads left to right.
 */
import { describe, expect, it } from 'vitest';
import { planAgentEdits, type AgentEdit, type CanvasNode } from '../agentEdits';
import { deserializePipeline, serializePipeline } from '../../services/pipelineSerializer';

const CATALOG = [
  {
    nodeId: 'upload-trigger',
    latestVersion: '1.0.0',
    title: 'Upload Trigger',
    category: 'triggers',
    connections: { inputs: [], outputs: [{ name: 'trigger', types: ['media'] }] },
  },
  {
    nodeId: 'analyze-image',
    latestVersion: '2.1.0',
    title: 'Analyze Image',
    category: 'ai',
    connections: {
      inputs: [{ name: 'image', types: ['image'], max_connections: 1 }],
      outputs: [
        { name: 'analysis', types: ['json'] },
        { name: 'error', types: ['error'] },
      ],
    },
  },
  {
    nodeId: 'save-metadata',
    latestVersion: '1.0.0',
    title: 'Save Metadata',
    category: 'utility',
    connections: {
      inputs: [{ name: 'upstream_result', types: ['json'] }],
      outputs: [],
    },
  },
  {
    nodeId: 'two-inputs',
    latestVersion: '1.0.0',
    title: 'Two Inputs',
    category: 'utility',
    connections: {
      inputs: [
        { name: 'left', types: ['any'] },
        { name: 'right', types: ['any'] },
      ],
      outputs: [],
    },
  },
];

const plan = (edits: AgentEdit[], nodes: CanvasNode[] = [], edges = []) =>
  planAgentEdits({ nodes, edges, catalog: CATALOG, edits });

const chain: AgentEdit[] = [
  { op: 'add_node', ref: 'trigger', nodeId: 'upload-trigger' },
  { op: 'add_node', ref: 'analyze', nodeId: 'analyze-image', settings: { prompt: 'describe' } },
  { op: 'add_node', ref: 'save', nodeId: 'save-metadata' },
  { op: 'connect', from: 'trigger', to: 'analyze' },
  { op: 'connect', from: 'analyze', to: 'save' },
];

describe('add and connect', () => {
  it('builds a chain from refs, settling each pair of ports', () => {
    const p = plan(chain);
    expect(p.results.every((r) => r.ok)).toBe(true);
    expect(p.nodes).toHaveLength(3);
    expect(p.edges.map((e) => [e.sourceHandle, e.targetHandle])).toEqual([
      ['trigger', 'image'],
      // `analysis` is chosen over the error port: the happy path wins when it is unique.
      ['analysis', 'upstream_result'],
    ]);
    expect(p.nodes.find((n) => n.id === p.refs.analyze)?.data.fieldValues).toEqual({
      prompt: 'describe',
    });
    expect(p.changed).toBe(true);
  });

  it('places a chain left to right', () => {
    const p = plan(chain);
    const x = (ref: string) => p.nodes.find((n) => n.id === p.refs[ref])!.position.x;
    expect(x('trigger')).toBeLessThan(x('analyze'));
    expect(x('analyze')).toBeLessThan(x('save'));
  });

  it('refuses an unknown node type and keeps going', () => {
    const p = plan([
      { op: 'add_node', ref: 'x', nodeId: 'no-such-node' },
      { op: 'add_node', ref: 'save', nodeId: 'save-metadata' },
    ]);
    expect(p.results[0]).toMatchObject({ ok: false });
    expect(p.results[0].error).toMatch(/unknown node type/);
    expect(p.results[1].ok).toBe(true);
    expect(p.nodes).toHaveLength(1);
  });

  it('refuses a version that is not the catalog one', () => {
    const p = plan([{ op: 'add_node', nodeId: 'analyze-image', version: '1.0.0' }]);
    expect(p.results[0].error).toMatch(/only version 2.1.0/);
  });

  it('says which ports exist when it cannot settle a pairing', () => {
    const p = plan([
      { op: 'add_node', ref: 'a', nodeId: 'analyze-image' },
      { op: 'add_node', ref: 'b', nodeId: 'two-inputs' },
      { op: 'connect', from: 'a', to: 'b' },
    ]);
    const result = p.results[2];
    expect(result.ok).toBe(false);
    expect(result.error).toMatch(/fromHandle \(analysis, error\)/);
    expect(result.error).toMatch(/toHandle \(left, right\)/);
    expect(p.edges).toHaveLength(0);
  });

  it('applies the manual-connect rules (an input that takes one connection)', () => {
    const p = plan([
      { op: 'add_node', ref: 't1', nodeId: 'upload-trigger' },
      { op: 'add_node', ref: 't2', nodeId: 'upload-trigger' },
      { op: 'add_node', ref: 'a', nodeId: 'analyze-image' },
      { op: 'connect', from: 't1', to: 'a' },
      { op: 'connect', from: 't2', to: 'a' },
    ]);
    expect(p.results[3].ok).toBe(true);
    expect(p.results[4].ok).toBe(false);
    expect(p.results[4].error).toMatch(/at most 1/);
  });

  it('refuses a duplicate connection', () => {
    const p = plan([...chain, { op: 'connect', from: 'trigger', to: 'analyze' }]);
    expect(p.results[5].error).toMatch(/already connected/);
  });

  it('gives duplicate labels a number', () => {
    const p = plan([
      { op: 'add_node', nodeId: 'save-metadata' },
      { op: 'add_node', nodeId: 'save-metadata' },
    ]);
    expect(p.nodes.map((n) => n.data.label)).toEqual(['Save Metadata', 'Save Metadata (2)']);
  });
});

describe('editing what is already on the canvas', () => {
  const existing = () => {
    const p = plan(chain);
    return { nodes: p.nodes, edges: p.edges, refs: p.refs };
  };

  it('finds a node by label, case-insensitive, and merges its settings', () => {
    const { nodes, edges } = existing();
    const p = planAgentEdits({
      nodes,
      edges,
      catalog: CATALOG,
      edits: [{ op: 'update_node', node: 'analyze image', settings: { prompt: null, model: 'm' } }],
    });
    expect(p.results[0].ok).toBe(true);
    const node = p.nodes.find((n) => n.data.label === 'Analyze Image')!;
    expect(node.data.fieldValues).toEqual({ model: 'm' });
  });

  describe('a node loaded from a saved pipeline (both parameter copies set)', () => {
    // The loader puts a step's parameters in `configuration` and `fieldValues`; the
    // serializer spreads `configuration` first and `fieldValues` over it. A key removed
    // from `fieldValues` only came back from `configuration` on save.
    const loaded = () =>
      deserializePipeline({
        nodes: [
          {
            nodeType: 'save-metadata',
            instanceId: 'n1',
            alias: 'save_metadata',
            category: 'utility',
            executionPattern: 'lambda',
            label: 'Save Metadata',
            version: '1.0.0',
            configuration: { metadata: { source: 'old' }, mode: 'merge' },
          },
        ],
        edges: [],
      } as unknown as Parameters<typeof deserializePipeline>[0]).nodes as unknown as CanvasNode[];

    const saved = (nodes: CanvasNode[]) =>
      serializePipeline(nodes as unknown as Parameters<typeof serializePipeline>[0], [])
        .configuration.nodes[0].configuration;

    it('a null setting is gone from the saved pipeline, not restored from the old copy', () => {
      const p = planAgentEdits({
        nodes: loaded(),
        edges: [],
        catalog: CATALOG,
        edits: [{ op: 'update_node', node: 'n1', settings: { metadata: null } }],
      });
      expect(p.results[0].ok).toBe(true);
      expect(p.nodes[0].data.fieldValues).toEqual({ mode: 'merge' });
      expect(p.nodes[0].data.configuration).toEqual({ mode: 'merge' });
      expect(saved(p.nodes)).toEqual({ mode: 'merge' });
    });

    it('a changed setting is saved with its new value', () => {
      const p = planAgentEdits({
        nodes: loaded(),
        edges: [],
        catalog: CATALOG,
        edits: [{ op: 'update_node', node: 'n1', settings: { mode: 'replace' } }],
      });
      expect(saved(p.nodes)).toEqual({ metadata: { source: 'old' }, mode: 'replace' });
    });
  });

  it('refuses an ambiguous label rather than guessing', () => {
    const first = plan([
      { op: 'add_node', nodeId: 'save-metadata', label: 'Store' },
      { op: 'add_node', nodeId: 'save-metadata', label: 'store' },
    ]);
    // The second is renamed "store (2)"; force two equal labels to test the guard.
    const nodes = first.nodes.map((n) => ({ ...n, data: { ...n.data, label: 'Store' } }));
    const p = planAgentEdits({
      nodes,
      edges: [],
      catalog: CATALOG,
      edits: [{ op: 'remove_node', node: 'store' }],
    });
    expect(p.results[0].error).toMatch(/names 2 nodes/);
    expect(p.nodes).toHaveLength(2);
  });

  it('removes a node with its connections', () => {
    const { nodes, edges, refs } = existing();
    const p = planAgentEdits({
      nodes,
      edges,
      catalog: CATALOG,
      edits: [{ op: 'remove_node', node: refs.analyze }],
    });
    expect(p.nodes).toHaveLength(2);
    expect(p.edges).toHaveLength(0);
  });

  it('disconnects by from and to', () => {
    const { nodes, edges, refs } = existing();
    const p = planAgentEdits({
      nodes,
      edges,
      catalog: CATALOG,
      edits: [{ op: 'disconnect', from: refs.trigger, to: refs.analyze }],
    });
    expect(p.results[0].ok).toBe(true);
    expect(p.edges).toHaveLength(1);
  });

  it('does not mutate its inputs', () => {
    const { nodes, edges, refs } = existing();
    const before = JSON.stringify({ nodes, edges });
    planAgentEdits({
      nodes,
      edges,
      catalog: CATALOG,
      edits: [
        { op: 'update_node', node: refs.analyze, settings: { prompt: 'x' } },
        { op: 'remove_node', node: refs.save },
      ],
    });
    expect(JSON.stringify({ nodes, edges })).toBe(before);
  });
});

describe('the rest', () => {
  it('sets the name without changing the graph', () => {
    const p = plan([{ op: 'set_name', name: '  Image tagging  ' }]);
    expect(p.name).toBe('Image tagging');
    expect(p.changed).toBe(false);
  });

  it('reports an unknown op by name', () => {
    const p = plan([{ op: 'explode' } as unknown as AgentEdit]);
    expect(p.results[0]).toMatchObject({ ok: false, op: 'explode' });
    expect(p.results[0].error).toMatch(/unknown op "explode"/);
  });

  it('refuses an update with nothing in it', () => {
    const p = plan([...chain, { op: 'update_node', node: 'save' }]);
    expect(p.results[5].error).toMatch(/nothing to change/);
  });
});
