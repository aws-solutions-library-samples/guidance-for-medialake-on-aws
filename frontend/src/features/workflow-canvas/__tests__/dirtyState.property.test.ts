/**
 * Dirty-State Tracking Property Tests
 *
 * Property-based tests for the WorkflowStore dirty-state tracking.
 * Tests Properties 8 and 9 from the design document.
 */

import { describe, it, expect, beforeEach } from 'vitest';
import * as fc from 'fast-check';
import { useWorkflowStore } from '../store/workflowStore';
import type { Edge } from '@xyflow/react';

// Helpers

/** Reset the store to initial state before each test */
function resetStore() {
  useWorkflowStore.getState().actions.resetWorkflow();
}

/** Seed the store with a set of nodes and edges, then mark as saved */
function seedAndSave(
  nodes: Array<{ id: string; position: { x: number; y: number }; label: string }>,
  edges: Array<{ id: string; source: string; target: string }>
) {
  const { actions } = useWorkflowStore.getState();

  // Add nodes via addNode
  for (const n of nodes) {
    actions.addNode(
      {
        nodeId: `node-def-${n.id}`,
        version: 'v1.0.0',
        title: n.label,
        category: 'action',
      },
      n.position
    );
  }

  // The store generates UUIDs for node IDs, so we need to remap
  // Instead, use setNodes/setEdges for deterministic IDs
  const storeNodes = nodes.map((n) => ({
    id: n.id,
    type: 'aiNode',
    position: n.position,
    data: {
      nodeId: `node-def-${n.id}`,
      version: 'v1.0.0',
      type: `node-def-${n.id}`,
      label: n.label,
      config: {
        type: `node-def-${n.id}`,
        label: n.label,
        category: 'AI Models' as const,
        color: '#6366f1',
        icon: 'box',
        description: '',
        fields: [],
        inputs: [],
        outputs: [],
        dynamicOutputs: false,
        defaultDynamicOutputs: undefined,
      },
      fieldValues: {},
      status: 'idle' as const,
    },
  }));

  const storeEdges: Edge[] = edges.map((e) => ({
    id: e.id,
    source: e.source,
    target: e.target,
  }));

  actions.setNodes(storeNodes);
  actions.setEdges(storeEdges);
  actions.markSaved();
}

// Generators

const positionArb = fc.record({
  x: fc.integer({ min: 0, max: 2000 }),
  y: fc.integer({ min: 0, max: 2000 }),
});

const nodeSpecArb = fc.record({
  id: fc.uuid(),
  position: positionArb,
  label: fc.string({ minLength: 1, maxLength: 30 }).filter((s) => /[a-zA-Z]/.test(s)),
});

const nodeSpecsArb = fc.array(nodeSpecArb, { minLength: 1, maxLength: 6 }).map((nodes) =>
  // Ensure unique IDs by overriding with index-based IDs
  nodes.map((n, i) => ({ ...n, id: `node-${i}` }))
);

/**
 * Mutation types that can be applied to the store after markSaved().
 * Each mutation changes nodes or edges in a way that should flip isDirty to true.
 */
type MutationType =
  'addNode' | 'removeNode' | 'updateNodeData' | 'updateNodePosition' | 'addEdge' | 'removeEdge';

const mutationTypeArb: fc.Arbitrary<MutationType> = fc.constantFrom(
  'addNode',
  'removeNode',
  'updateNodeData',
  'updateNodePosition',
  'addEdge',
  'removeEdge'
);

/** Apply a mutation to the store. Returns true if the mutation was actually applicable. */
function applyMutation(mutation: MutationType): boolean {
  const { actions, nodes, edges } = useWorkflowStore.getState();

  switch (mutation) {
    case 'addNode': {
      actions.addNode(
        {
          nodeId: 'new-node-def',
          version: 'v1.0.0',
          title: 'New Node',
          category: 'action',
        },
        { x: 500, y: 500 }
      );
      return true;
    }
    case 'removeNode': {
      if (nodes.length === 0) return false;
      actions.removeNodes([nodes[0].id]);
      return true;
    }
    case 'updateNodeData': {
      if (nodes.length === 0) return false;
      actions.updateNodeData(nodes[0].id, { label: 'Updated Label' });
      return true;
    }
    case 'updateNodePosition': {
      if (nodes.length === 0) return false;
      const currentPos = nodes[0].position;
      actions.updateNodePosition(nodes[0].id, {
        x: currentPos.x + 100,
        y: currentPos.y + 100,
      });
      return true;
    }
    case 'addEdge': {
      if (nodes.length < 2) return false;
      const newEdge: Edge = {
        id: `new-edge-${Date.now()}`,
        source: nodes[0].id,
        target: nodes[1].id,
      };
      actions.addEdge(newEdge);
      return true;
    }
    case 'removeEdge': {
      if (edges.length === 0) return false;
      actions.removeEdge(edges[0].id);
      return true;
    }
  }
}

// Property Tests

describe('Dirty-State Tracking Property Tests', () => {
  beforeEach(() => {
    resetStore();
  });

  // Dirty state tracks mutations
  describe('Dirty state tracks mutations', () => {
    /**
     * After markSaved(), any mutation to nodes or edges causes isDirty to be true.
     */
    it('any mutation after markSaved() sets isDirty to true', () => {
      fc.assert(
        fc.property(nodeSpecsArb, mutationTypeArb, (nodeSpecs, mutation) => {
          resetStore();

          // Seed with nodes and no edges, then mark saved
          seedAndSave(
            nodeSpecs,
            // Add an edge if we have 2+ nodes (needed for removeEdge mutation)
            nodeSpecs.length >= 2
              ? [{ id: 'edge-0', source: nodeSpecs[0].id, target: nodeSpecs[1].id }]
              : []
          );

          // Verify baseline: isDirty should be false after markSaved
          expect(useWorkflowStore.getState().isDirty).toBe(false);

          // Apply the mutation
          const applied = applyMutation(mutation);

          // If the mutation was applicable, isDirty must be true
          if (applied) {
            expect(useWorkflowStore.getState().isDirty).toBe(true);
          }
        }),
        { numRuns: 200 }
      );
    });

    it('addNode after markSaved always sets isDirty to true', () => {
      fc.assert(
        fc.property(nodeSpecsArb, (nodeSpecs) => {
          resetStore();
          seedAndSave(nodeSpecs, []);

          expect(useWorkflowStore.getState().isDirty).toBe(false);

          useWorkflowStore.getState().actions.addNode(
            {
              nodeId: 'extra-node',
              version: 'v1.0.0',
              title: 'Extra',
              category: 'trigger',
            },
            { x: 999, y: 999 }
          );

          expect(useWorkflowStore.getState().isDirty).toBe(true);
        }),
        { numRuns: 100 }
      );
    });

    it('updateNodePosition after markSaved sets isDirty to true', () => {
      fc.assert(
        fc.property(nodeSpecsArb, positionArb, (nodeSpecs, newPos) => {
          resetStore();
          seedAndSave(nodeSpecs, []);

          expect(useWorkflowStore.getState().isDirty).toBe(false);

          const firstNodeId = useWorkflowStore.getState().nodes[0].id;
          useWorkflowStore.getState().actions.updateNodePosition(firstNodeId, newPos);

          // Position changed → dirty (unless newPos happens to equal current, which is astronomically unlikely with random ints)
          const state = useWorkflowStore.getState();
          const node = state.nodes.find((n) => n.id === firstNodeId);
          if (
            node &&
            (node.position.x !== nodeSpecs[0].position.x ||
              node.position.y !== nodeSpecs[0].position.y)
          ) {
            expect(state.isDirty).toBe(true);
          }
        }),
        { numRuns: 100 }
      );
    });
  });

  // Mark-saved resets dirty state
  describe('Mark-saved resets dirty state', () => {
    /**
     * Calling markSaved() sets isDirty to false and saved snapshot equals current state.
     */
    it('markSaved() always sets isDirty to false regardless of prior state', () => {
      fc.assert(
        fc.property(nodeSpecsArb, mutationTypeArb, (nodeSpecs, mutation) => {
          resetStore();

          // Seed and save
          seedAndSave(
            nodeSpecs,
            nodeSpecs.length >= 2
              ? [{ id: 'edge-0', source: nodeSpecs[0].id, target: nodeSpecs[1].id }]
              : []
          );

          // Apply a mutation to make the store dirty
          applyMutation(mutation);

          // Now call markSaved — isDirty must become false
          useWorkflowStore.getState().actions.markSaved();

          expect(useWorkflowStore.getState().isDirty).toBe(false);
        }),
        { numRuns: 200 }
      );
    });

    it('markSaved() sets lastSavedSnapshot to a non-null value', () => {
      fc.assert(
        fc.property(nodeSpecsArb, (nodeSpecs) => {
          resetStore();

          // Seed nodes without saving
          const storeNodes = nodeSpecs.map((n) => ({
            id: n.id,
            type: 'aiNode',
            position: n.position,
            data: {
              nodeId: `node-def-${n.id}`,
              version: 'v1.0.0',
              type: `node-def-${n.id}`,
              label: n.label,
              config: {
                type: `node-def-${n.id}`,
                label: n.label,
                category: 'AI Models' as const,
                color: '#6366f1',
                icon: 'box',
                description: '',
                fields: [],
                inputs: [],
                outputs: [],
                dynamicOutputs: false,
                defaultDynamicOutputs: undefined,
              },
              fieldValues: {},
              status: 'idle' as const,
            },
          }));

          useWorkflowStore.getState().actions.setNodes(storeNodes);

          // Before markSaved, lastSavedSnapshot is null (fresh store)
          expect(useWorkflowStore.getState().lastSavedSnapshot).toBeNull();

          // Call markSaved
          useWorkflowStore.getState().actions.markSaved();

          // After markSaved, snapshot is non-null and isDirty is false
          const state = useWorkflowStore.getState();
          expect(state.lastSavedSnapshot).not.toBeNull();
          expect(state.isDirty).toBe(false);
        }),
        { numRuns: 100 }
      );
    });

    it('markSaved() snapshot matches current state (no immediate drift)', () => {
      fc.assert(
        fc.property(nodeSpecsArb, (nodeSpecs) => {
          resetStore();

          seedAndSave(nodeSpecs, []);

          // Immediately after markSaved, isDirty is false
          expect(useWorkflowStore.getState().isDirty).toBe(false);

          // Calling markSaved again should still be false (idempotent)
          useWorkflowStore.getState().actions.markSaved();
          expect(useWorkflowStore.getState().isDirty).toBe(false);
        }),
        { numRuns: 100 }
      );
    });

    it('markSaved() after multiple mutations resets dirty state', () => {
      fc.assert(
        fc.property(
          nodeSpecsArb,
          fc.array(mutationTypeArb, { minLength: 1, maxLength: 5 }),
          (nodeSpecs, mutations) => {
            resetStore();

            seedAndSave(
              nodeSpecs,
              nodeSpecs.length >= 2
                ? [{ id: 'edge-0', source: nodeSpecs[0].id, target: nodeSpecs[1].id }]
                : []
            );

            // Apply multiple mutations
            for (const mutation of mutations) {
              applyMutation(mutation);
            }

            // markSaved resets dirty state
            useWorkflowStore.getState().actions.markSaved();

            expect(useWorkflowStore.getState().isDirty).toBe(false);
            expect(useWorkflowStore.getState().lastSavedSnapshot).not.toBeNull();
          }
        ),
        { numRuns: 100 }
      );
    });
  });
});
