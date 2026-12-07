/**
 * Resolving a proposed change set against the node catalog, and the handoff that
 * carries it across the navigation.
 *
 * The agent names nodes by catalog id and nothing else; the store needs a spec
 * carrying version, title, category and handle lists, because a node built without
 * them has no handles and no edge can attach. Resolution therefore happens on the
 * canvas, and these tests pin that a resolved spec is complete.
 */
import { describe, it, expect, beforeEach } from 'vitest';
import { resolveChangeSetSpecs, specFromCatalogNode } from '../resolveChangeSet';
import {
  setPendingCanvasChangeSet,
  consumePendingCanvasChangeSet,
  hasPendingCanvasChangeSet,
  clearPendingCanvasChangeSet,
} from '../pendingChangeSet';

const CATALOG = [
  {
    nodeId: 'agent_trigger',
    latestVersion: '1.0.0',
    title: 'Agent Trigger',
    category: 'triggers',
    connections: {
      inputs: [],
      outputs: [{ name: 'output', types: ['media'], label: 'Asset' }],
    },
  },
  {
    nodeId: 'analyze_image',
    latestVersion: '2.1.0',
    title: 'Analyze Image',
    category: 'ai',
    connections: {
      inputs: [{ name: 'input', types: ['image'], label: null, required: true }],
      outputs: [{ name: 'output', types: ['json'] }],
    },
  },
];

describe('specFromCatalogNode', () => {
  it('carries the fields the store needs to build handles', () => {
    // Without version the store skips the node outright; without the handle lists
    // the node renders with nothing to connect to.
    const spec = specFromCatalogNode(CATALOG[1]);
    expect(spec).toMatchObject({
      nodeId: 'analyze_image',
      version: '2.1.0',
      title: 'Analyze Image',
      category: 'ai',
    });
    // The spec carries the whole handle contract, not just the derived type
    // mirror: the node face draws `kinds`, the hover card reads `description`,
    // and the reference picker needs an output's fields.
    expect(spec.inputs).toEqual([
      {
        name: 'input',
        types: ['image'],
        kinds: undefined,
        shape: null,
        description: null,
        label: undefined,
        required: true,
      },
    ]);
    expect(spec.outputs).toEqual([
      {
        name: 'output',
        types: ['json'],
        kinds: undefined,
        shape: null,
        description: null,
        label: undefined,
        outputSchema: undefined,
      },
    ]);
  });
});

describe('resolveChangeSetSpecs', () => {
  it('resolves every named node against the catalog', () => {
    const { changeSet, unknownNodeIds } = resolveChangeSetSpecs(
      {
        addNodes: [
          { ref: 'a', nodeId: 'agent_trigger' },
          { ref: 'b', nodeId: 'analyze_image', fieldValues: { prompt: 'hi' } },
        ],
        addConnections: [{ from: 'a', fromHandle: 'output', to: 'b', toHandle: 'input' }],
      },
      CATALOG
    );
    expect(unknownNodeIds).toEqual([]);
    expect(changeSet.addNodes).toHaveLength(2);
    expect(changeSet.addNodes?.[1]).toMatchObject({
      ref: 'b',
      fieldValues: { prompt: 'hi' },
    });
    expect(changeSet.addNodes?.[1].spec.version).toBe('2.1.0');
    expect(changeSet.addConnections).toHaveLength(1);
  });

  it('reports an unknown node instead of substituting one', () => {
    const { changeSet, unknownNodeIds } = resolveChangeSetSpecs(
      { addNodes: [{ ref: 'a', nodeId: 'does_not_exist' }], addConnections: [] },
      CATALOG
    );
    expect(unknownNodeIds).toEqual(['does_not_exist']);
    expect(changeSet.addNodes).toEqual([]);
  });

  it('applies what it can and drops edges to what it could not', () => {
    // A partial canvas the user can finish beats an empty one — but an edge rewired
    // around the gap would look finished and be wrong.
    const { changeSet, unknownNodeIds, unresolvedConnections } = resolveChangeSetSpecs(
      {
        addNodes: [
          { ref: 'a', nodeId: 'agent_trigger' },
          { ref: 'b', nodeId: 'missing_node' },
        ],
        addConnections: [{ from: 'a', fromHandle: 'output', to: 'b', toHandle: 'input' }],
      },
      CATALOG
    );
    expect(unknownNodeIds).toEqual(['missing_node']);
    expect(changeSet.addNodes).toHaveLength(1);
    expect(changeSet.addConnections).toEqual([]);
    // Not double-reported: the unknown node already explains the missing edge.
    expect(unresolvedConnections).toEqual([]);
  });
});

/**
 * Handle-name resolution, against a catalog with the handle names the shipped nodes
 * really have.
 *
 * This is the fix for the reported bug. The agent omits handle names or invents
 * `output`/`input`, `applyChangeSet` validates each edge against the node's real
 * handles and drops the misses without a word, so the canvas opened with the right
 * nodes and none of the wiring. The names only exist in the catalog, so the guess is
 * made from the catalog or not at all.
 */
const REAL_CATALOG = [
  {
    nodeId: 'agent-trigger',
    latestVersion: '1.0.0',
    title: 'Agent Trigger',
    category: 'triggers',
    connections: { inputs: [], outputs: [{ name: 'trigger', types: ['any'] }] },
  },
  {
    nodeId: 'analyze-image',
    latestVersion: '1.0.0',
    title: 'Analyze Image',
    category: 'ai',
    connections: {
      inputs: [{ name: 'image', types: ['image', 'media'], required: false }],
      outputs: [
        { name: 'analysis', types: ['data'] },
        { name: 'failure', types: ['error'] },
      ],
    },
  },
  {
    nodeId: 'update-asset-metadata',
    latestVersion: '1.0.0',
    title: 'Update Asset Metadata',
    category: 'asset',
    connections: {
      inputs: [{ name: 'upstream_result', types: ['any'], required: true }],
      outputs: [{ name: 'metadata_updated', types: ['asset_metadata'] }],
    },
  },
  {
    nodeId: 'conditional-branch',
    latestVersion: '1.0.0',
    title: 'Conditional Branch',
    category: 'flow',
    connections: {
      inputs: [{ name: 'input', types: ['any'] }],
      outputs: [{ name: 'default', types: ['any'] }],
      dynamic_outputs: {
        enabled: true,
        mode: 'field_driven',
        source_field: 'branches',
        output_template: { name_prefix: 'branch_', name_from: 'id', types: ['any'] },
        min_outputs: 1,
        max_outputs: 20,
        static_outputs: ['default'],
      },
    },
  },
  {
    nodeId: 'two-input-node',
    latestVersion: '1.0.0',
    title: 'Two Input Node',
    category: 'ai',
    connections: {
      inputs: [
        { name: 'left', types: ['any'] },
        { name: 'right', types: ['any'] },
      ],
      outputs: [{ name: 'merged', types: ['any'] }],
    },
  },
];

const resolveOne = (
  from: string,
  to: string,
  handles: { fromHandle?: string; toHandle?: string } = {}
) =>
  resolveChangeSetSpecs(
    {
      addNodes: [
        { ref: 'a', nodeId: from },
        { ref: 'b', nodeId: to },
      ],
      addConnections: [{ from: 'a', to: 'b', ...handles }],
    },
    REAL_CATALOG
  );

describe('handle resolution against the catalog', () => {
  it('keeps the real handle names when the agent states them', () => {
    const { changeSet } = resolveOne('agent-trigger', 'analyze-image', {
      fromHandle: 'trigger',
      toHandle: 'image',
    });
    expect(changeSet.addConnections).toEqual([
      { from: 'a', to: 'b', fromHandle: 'trigger', toHandle: 'image' },
    ]);
  });

  it('infers both handles when the agent states neither', () => {
    const { changeSet, unresolvedConnections } = resolveOne('agent-trigger', 'analyze-image');
    expect(unresolvedConnections).toEqual([]);
    expect(changeSet.addConnections).toEqual([
      { from: 'a', to: 'b', fromHandle: 'trigger', toHandle: 'image' },
    ]);
  });

  it('replaces the invented output/input names with the real ones', () => {
    // The exact payload that produced a canvas of unconnected nodes: passing these
    // through meant `isValidConnection` found no such handles and dropped the edge.
    const { changeSet } = resolveOne('agent-trigger', 'analyze-image', {
      fromHandle: 'output',
      toHandle: 'input',
    });
    expect(changeSet.addConnections).toEqual([
      { from: 'a', to: 'b', fromHandle: 'trigger', toHandle: 'image' },
    ]);
  });

  it('prefers the result output over the failure branch', () => {
    // analyze-image offers `analysis` (data) and `failure` (error), and both are
    // technically compatible with an `any` input — so without the error-branch
    // preference the most ordinary two-node pipeline would come out ambiguous.
    const { changeSet, unresolvedConnections } = resolveOne(
      'analyze-image',
      'update-asset-metadata'
    );
    expect(unresolvedConnections).toEqual([]);
    expect(changeSet.addConnections).toEqual([
      { from: 'a', to: 'b', fromHandle: 'analysis', toHandle: 'upstream_result' },
    ]);
  });

  it('completes the half the agent left out', () => {
    const { changeSet } = resolveOne('analyze-image', 'update-asset-metadata', {
      fromHandle: 'analysis',
    });
    expect(changeSet.addConnections?.[0].toHandle).toBe('upstream_result');

    const other = resolveOne('analyze-image', 'update-asset-metadata', {
      toHandle: 'upstream_result',
    });
    expect(other.changeSet.addConnections?.[0].fromHandle).toBe('analysis');
  });

  it('accepts a dynamic branch handle the catalog cannot list', () => {
    // conditional-branch grows `branch_{rule}` from its own field values, so the
    // name is legitimate despite being absent from connections.outputs.
    const { changeSet, unresolvedConnections } = resolveOne(
      'conditional-branch',
      'update-asset-metadata',
      { fromHandle: 'branch_hi_res' }
    );
    expect(unresolvedConnections).toEqual([]);
    expect(changeSet.addConnections).toEqual([
      { from: 'a', to: 'b', fromHandle: 'branch_hi_res', toHandle: 'upstream_result' },
    ]);
  });

  it('reports an ambiguous pairing instead of picking one', () => {
    // Two equally valid inputs. Guessing would produce a pipeline that looks wired
    // and computes the wrong thing, which is worse than a visible gap.
    const { changeSet, unresolvedConnections } = resolveOne('agent-trigger', 'two-input-node');
    expect(changeSet.addConnections).toEqual([]);
    expect(unresolvedConnections).toEqual([{ from: 'Agent Trigger', to: 'Two Input Node' }]);
  });

  it('reports rather than forcing a type-incompatible stated handle', () => {
    // `metadata_updated` is asset_metadata; analyze-image only takes image/media.
    const { changeSet, unresolvedConnections } = resolveOne(
      'update-asset-metadata',
      'analyze-image',
      { fromHandle: 'metadata_updated' }
    );
    expect(changeSet.addConnections).toEqual([]);
    expect(unresolvedConnections).toHaveLength(1);
  });
});

describe('the pending change set handoff', () => {
  beforeEach(() => clearPendingCanvasChangeSet());

  it('carries a change set to the next canvas', () => {
    expect(hasPendingCanvasChangeSet()).toBe(false);
    setPendingCanvasChangeSet({
      addNodes: [{ ref: 'a', nodeId: 'agent_trigger' }],
      addConnections: [],
    });
    expect(hasPendingCanvasChangeSet()).toBe(true);
    expect(consumePendingCanvasChangeSet()?.addNodes[0].nodeId).toBe('agent_trigger');
  });

  it('consumes once, so a remount cannot rebuild the same nodes', () => {
    setPendingCanvasChangeSet({
      addNodes: [{ ref: 'a', nodeId: 'agent_trigger' }],
      addConnections: [],
    });
    expect(consumePendingCanvasChangeSet()).not.toBeNull();
    expect(consumePendingCanvasChangeSet()).toBeNull();
    expect(hasPendingCanvasChangeSet()).toBe(false);
  });

  it('replaces an unconsumed proposal with the newer one', () => {
    // The newer proposal is the one the user just approved.
    setPendingCanvasChangeSet({
      addNodes: [{ ref: 'a', nodeId: 'agent_trigger' }],
      addConnections: [],
    });
    setPendingCanvasChangeSet({
      addNodes: [{ ref: 'b', nodeId: 'analyze_image' }],
      addConnections: [],
    });
    expect(consumePendingCanvasChangeSet()?.addNodes[0].nodeId).toBe('analyze_image');
  });
});
