/**
 * Reading a change set out of the agent's payload.
 *
 * The canonical shape is `{addNodes, addConnections}` — what the capability
 * registry declares. The `create_pipeline` variant is also accepted because the
 * agent emits it in practice: asked to build a pipeline it produced
 * `{"operation":"create_pipeline","pipeline":{"nodes":[…]}}`, a perfectly good
 * pipeline that nothing could apply. These tests pin both, and pin the one thing
 * that is NOT tolerated — a node with no identifiable catalog id.
 */
import { describe, it, expect } from 'vitest';
import { normaliseChangeSetPayload } from '../normaliseChangeSet';
import REAL_PAYLOAD from './fixtures/agentChangeSet.json';
import REAL_PAYLOAD_NESTED from './fixtures/agentChangeSetNested.json';

/**
 * Two payloads from consecutive live runs of the SAME request.
 *
 * They differ in where the nodes live and in what the edges call their endpoints —
 * `sourceNodeInstanceId` in one, `sourceNodeId` in the other. That instability is
 * why endpoints are matched by key shape rather than by an allowlist: the second
 * spelling silently dropped every edge and produced a pipeline with three nodes and
 * no connections.
 */
describe('the second live shape — nested, with different endpoint keys', () => {
  it('finds the nodes under pipeline', () => {
    const result = normaliseChangeSetPayload(REAL_PAYLOAD_NESTED);
    expect(result?.addNodes.map((n) => n.nodeId)).toEqual([
      'agent-trigger',
      'analyze-image',
      'update-asset-metadata',
    ]);
    expect(result?.addNodes.map((n) => n.ref)).toEqual([
      'node_trigger',
      'node_analyze',
      'node_write',
    ]);
  });

  it('reads sourceNodeId / targetNodeId edges', () => {
    const result = normaliseChangeSetPayload(REAL_PAYLOAD_NESTED);
    expect(result?.addConnections).toEqual([
      { from: 'node_trigger', fromHandle: 'trigger', to: 'node_analyze', toHandle: 'image' },
      {
        from: 'node_analyze',
        fromHandle: 'analysis',
        to: 'node_write',
        toHandle: 'upstream_result',
      },
    ]);
  });
});

describe('endpoint keys are matched by shape, not by name', () => {
  const cases: Array<[string, Record<string, unknown>]> = [
    ['from/to', { from: 'a', to: 'b' }],
    ['source/target', { source: 'a', target: 'b' }],
    ['sourceNodeId', { sourceNodeId: 'a', targetNodeId: 'b' }],
    ['sourceNodeInstanceId', { sourceNodeInstanceId: 'a', targetNodeInstanceId: 'b' }],
    ['snake_case', { source_node_id: 'a', target_node_id: 'b' }],
    ['fromNode/toNode', { fromNode: 'a', toNode: 'b' }],
  ];

  it.each(cases)('reads %s', (_name, edge) => {
    const result = normaliseChangeSetPayload({
      addNodes: [
        { ref: 'a', nodeId: 'agent-trigger' },
        { ref: 'b', nodeId: 'analyze-image' },
      ],
      addConnections: [edge],
    });
    expect(result?.addConnections).toHaveLength(1);
    expect(result?.addConnections[0]).toMatchObject({ from: 'a', to: 'b' });
  });

  it('never mistakes a handle key for the node it belongs to', () => {
    const result = normaliseChangeSetPayload({
      addNodes: [
        { ref: 'a', nodeId: 'agent-trigger' },
        { ref: 'b', nodeId: 'analyze-image' },
      ],
      addConnections: [
        { sourceHandle: 'trigger', sourceNodeId: 'a', targetHandle: 'image', targetNodeId: 'b' },
      ],
    });
    expect(result?.addConnections[0]).toEqual({
      from: 'a',
      fromHandle: 'trigger',
      to: 'b',
      toHandle: 'image',
    });
  });
});

/**
 * The payload a live agent actually produced, captured verbatim.
 *
 * Kept as a fixture because the shape was guessed twice and wrong twice: the nodes
 * are at the ROOT (only name/description/tags sit under `pipeline`), refs are
 * `instanceId`, parameters are `config`, and connections use
 * `sourceNodeInstanceId`/`targetNodeInstanceId` with real handle names. Every one of
 * those differs from the schema the registry declares.
 */
describe('the payload a live agent produced', () => {
  it('reads all three nodes', () => {
    const result = normaliseChangeSetPayload(REAL_PAYLOAD);
    expect(result?.addNodes.map((n) => n.nodeId)).toEqual([
      'agent-trigger',
      'analyze-image',
      'update-asset-metadata',
    ]);
  });

  it('uses instanceId as the ref, because the connections name those', () => {
    const result = normaliseChangeSetPayload(REAL_PAYLOAD);
    expect(result?.addNodes.map((n) => n.ref)).toEqual([
      'node_agent_trigger',
      'node_analyze_image',
      'node_update_metadata',
    ]);
  });

  it('keeps both connections with their real handle names', () => {
    // Substituting output/input here would turn valid edges into rejected ones:
    // the store validates against the node's actual handles.
    const result = normaliseChangeSetPayload(REAL_PAYLOAD);
    expect(result?.addConnections).toEqual([
      {
        from: 'node_agent_trigger',
        fromHandle: 'trigger',
        to: 'node_analyze_image',
        toHandle: 'image',
      },
      {
        from: 'node_analyze_image',
        fromHandle: 'analysis',
        to: 'node_update_metadata',
        toHandle: 'upstream_result',
      },
    ]);
  });

  it('carries each node config through as field values', () => {
    const result = normaliseChangeSetPayload(REAL_PAYLOAD);
    const analyze = result?.addNodes.find((n) => n.nodeId === 'analyze-image');
    expect(analyze?.fieldValues).toMatchObject({ model: expect.anything() });
  });

  it('keeps the positions the agent chose', () => {
    const result = normaliseChangeSetPayload(REAL_PAYLOAD);
    expect(result?.addNodes[0].position).toEqual({ x: 100, y: 200 });
  });
});

describe('normaliseChangeSetPayload', () => {
  it('reads the canonical shape', () => {
    const result = normaliseChangeSetPayload({
      addNodes: [{ ref: 'n1', spec: { nodeId: 'agent_trigger' } }],
      addConnections: [{ from: 'n1', fromHandle: 'output', to: 'n1', toHandle: 'input' }],
    });
    expect(result?.addNodes).toEqual([{ ref: 'n1', nodeId: 'agent_trigger' }]);
    expect(result?.addConnections).toHaveLength(1);
  });

  it('reads the create_pipeline shape the agent actually emits', () => {
    // Taken from a real proposal.
    const result = normaliseChangeSetPayload({
      operation: 'create_pipeline',
      pipeline: {
        name: 'Describe Image',
        nodes: [
          { id: 'node_trigger', nodeId: 'agent_trigger', parameters: {} },
          { id: 'node_analyze', nodeId: 'analyze_image', parameters: { prompt: 'describe' } },
        ],
        connections: [{ from: 'node_trigger', to: 'node_analyze' }],
      },
    });
    expect(result?.addNodes.map((n) => n.nodeId)).toEqual(['agent_trigger', 'analyze_image']);
    // The node's own id becomes its ref, because that is what its connections name.
    expect(result?.addNodes.map((n) => n.ref)).toEqual(['node_trigger', 'node_analyze']);
    expect(result?.addConnections).toEqual([{ from: 'node_trigger', to: 'node_analyze' }]);
  });

  it('carries node parameters through as field values', () => {
    const result = normaliseChangeSetPayload({
      pipeline: { nodes: [{ id: 'a', nodeId: 'analyze_image', parameters: { prompt: 'hi' } }] },
    });
    expect(result?.addNodes[0].fieldValues).toEqual({ prompt: 'hi' });
  });

  it('leaves an omitted handle name absent instead of inventing one', () => {
    // These used to be filled in as `output`/`input`. Of the 132 shipped node types
    // only 8 declare an output named `output` and only 18 of the 122 with inputs
    // declare one named `input`, so that default was wrong roughly nine times in
    // ten — and the store rejects an edge naming a handle the node does not have
    // while still placing the node, which is the reported symptom exactly. An
    // absent handle is resolved against the catalog in resolveChangeSetSpecs.
    const result = normaliseChangeSetPayload({
      addNodes: [
        { ref: 'a', nodeId: 'agent_trigger' },
        { ref: 'b', nodeId: 'analyze_image' },
      ],
      addConnections: [{ from: 'a', to: 'b' }],
    });
    expect(result?.addConnections).toEqual([{ from: 'a', to: 'b' }]);
    expect(result?.addConnections[0]).not.toHaveProperty('fromHandle');
    expect(result?.addConnections[0]).not.toHaveProperty('toHandle');
  });

  it('keeps a handle name the payload does state', () => {
    const result = normaliseChangeSetPayload({
      addNodes: [
        { ref: 'a', nodeId: 'agent_trigger' },
        { ref: 'b', nodeId: 'analyze_image' },
      ],
      addConnections: [{ from: 'a', fromHandle: 'trigger', to: 'b' }],
    });
    expect(result?.addConnections[0]).toEqual({ from: 'a', to: 'b', fromHandle: 'trigger' });
  });

  it('drops a node with no identifiable catalog id', () => {
    // Nothing to resolve against the catalog, and guessing would place a node the
    // user never approved.
    const result = normaliseChangeSetPayload({
      addNodes: [{ ref: 'a' }, { ref: 'b', nodeId: 'analyze_image' }],
    });
    expect(result?.addNodes).toHaveLength(1);
    expect(result?.addNodes[0].nodeId).toBe('analyze_image');
  });

  it('drops a connection naming a node outside the change set', () => {
    const result = normaliseChangeSetPayload({
      addNodes: [{ ref: 'a', nodeId: 'agent_trigger' }],
      addConnections: [{ from: 'a', to: 'ghost' }],
    });
    expect(result?.addConnections).toEqual([]);
  });

  it('returns null when there is nothing to build', () => {
    expect(normaliseChangeSetPayload({})).toBeNull();
    expect(normaliseChangeSetPayload(null)).toBeNull();
    expect(normaliseChangeSetPayload('nope')).toBeNull();
    expect(normaliseChangeSetPayload({ addNodes: [] })).toBeNull();
  });

  it('never throws on arbitrary model output', () => {
    const junk = [
      { addNodes: 'not an array' },
      { pipeline: { nodes: [null, 42, 'x'] } },
      { addNodes: [{ ref: 1, nodeId: 2 }] },
      { pipeline: 'string' },
    ];
    for (const payload of junk) {
      expect(() => normaliseChangeSetPayload(payload)).not.toThrow();
    }
  });
});
