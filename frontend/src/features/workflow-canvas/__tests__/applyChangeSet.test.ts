/**
 * `applyChangeSet` — what actually lands on the canvas when the agent's proposal is
 * applied, and what it reports about the parts that did not.
 *
 * This is the last gate an agent-proposed edge passes through, and it was the one
 * with no test. It validates each connection against the node's real handles and
 * counts the misses, and for a long time every caller threw that count away — so a
 * change set whose wiring was rejected wholesale was indistinguishable from one that
 * applied cleanly. Nodes appeared, edges did not, nothing said why.
 */
import { describe, it, expect, beforeEach } from 'vitest';
import { useWorkflowStore } from '../store/workflowStore';
import type { AddNodeSpec } from '../store/workflowStore';

const trigger: AddNodeSpec = {
  nodeId: 'agent-trigger',
  version: '1.0.0',
  title: 'Agent Trigger',
  category: 'triggers',
  inputs: [],
  outputs: [{ name: 'trigger', types: ['any'] }],
};

const analyze: AddNodeSpec = {
  nodeId: 'analyze-image',
  version: '1.0.0',
  title: 'Analyze Image',
  category: 'ai',
  inputs: [{ name: 'image', types: ['image', 'media'] }],
  outputs: [{ name: 'analysis', types: ['data'] }],
};

/** conditional-branch: one static output plus `branch_*` grown from field values. */
const branch: AddNodeSpec = {
  nodeId: 'conditional-branch',
  version: '1.0.0',
  title: 'Conditional Branch',
  category: 'flow',
  inputs: [{ name: 'input', types: ['any'] }],
  outputs: [{ name: 'default', types: ['any'] }],
  dynamicOutputs: {
    enabled: true,
    mode: 'field_driven',
    source_field: 'branches',
    output_template: { name_prefix: 'branch_', name_from: 'id', types: ['any'] },
    min_outputs: 1,
    max_outputs: 20,
    static_outputs: ['default'],
  },
};

const apply = (changeSet: Parameters<ReturnType<typeof getActions>['applyChangeSet']>[0]) =>
  getActions().applyChangeSet(changeSet);

const getActions = () => useWorkflowStore.getState().actions;

describe('applyChangeSet', () => {
  beforeEach(() => getActions().resetWorkflow());

  it('adds the nodes and the edge between them', () => {
    const result = apply({
      addNodes: [
        { ref: 'a', spec: trigger },
        { ref: 'b', spec: analyze },
      ],
      addConnections: [{ from: 'a', fromHandle: 'trigger', to: 'b', toHandle: 'image' }],
    });
    expect(result).toEqual({ nodesAdded: 2, edgesAdded: 1, edgesRejected: 0 });
    expect(useWorkflowStore.getState().edges).toHaveLength(1);
  });

  it('rejects an edge naming a handle the node does not have, and says so', () => {
    // `output`/`input` are the names the agent invents; almost no node declares
    // them. The node is still added, which is why the bug looked like "the agent
    // does not connect anything" rather than an error.
    const result = apply({
      addNodes: [
        { ref: 'a', spec: trigger },
        { ref: 'b', spec: analyze },
      ],
      addConnections: [{ from: 'a', fromHandle: 'output', to: 'b', toHandle: 'input' }],
    });
    expect(result.nodesAdded).toBe(2);
    expect(result.edgesAdded).toBe(0);
    expect(result.edgesRejected).toBe(1);
  });

  it('accepts an edge on a dynamic branch handle', () => {
    // The handle only exists once it is computed from the node's own field values.
    // Taking `buildNodeConfig`'s always-undefined `defaultDynamicOutputs` verbatim
    // gave the node no branch handles at all, so every such edge was rejected while
    // the node still drew — the same silent drop from the opposite direction.
    const result = apply({
      addNodes: [
        {
          ref: 'a',
          spec: branch,
          fieldValues: { branches: [{ id: 'hi_res', label: 'High res' }] },
        },
        { ref: 'b', spec: analyze },
      ],
      addConnections: [{ from: 'a', fromHandle: 'branch_hi_res', to: 'b', toHandle: 'image' }],
    });
    expect(result.edgesRejected).toBe(0);
    expect(result.edgesAdded).toBe(1);
    expect(useWorkflowStore.getState().nodes[0].data.dynamicOutputs).toEqual([
      expect.objectContaining({ id: 'branch_hi_res' }),
    ]);
  });

  it('still honours the static output alongside the dynamic ones', () => {
    const result = apply({
      addNodes: [
        { ref: 'a', spec: branch, fieldValues: { branches: [{ id: 'hi_res' }] } },
        { ref: 'b', spec: analyze },
      ],
      addConnections: [{ from: 'a', fromHandle: 'default', to: 'b', toHandle: 'image' }],
    });
    expect(result.edgesAdded).toBe(1);
  });

  it('reports zero edges added when the change set proposed none', () => {
    // The signal the canvas needs to warn the user: nodes with nothing between them
    // is not a pipeline, and the proposal card never mentioned connections.
    const result = apply({
      addNodes: [
        { ref: 'a', spec: trigger },
        { ref: 'b', spec: analyze },
      ],
      addConnections: [],
    });
    expect(result).toEqual({ nodesAdded: 2, edgesAdded: 0, edgesRejected: 0 });
  });
});
