/**
 * Pipeline Serializer Property Tests
 *
 * Property-based tests for pipeline serialization round-trip.
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import {
  serializePipeline,
  deserializePipeline,
  type StoreNode,
} from '../services/pipelineSerializer';
import type { Edge } from '@xyflow/react';

// Generators

const positionArb = fc.record({
  x: fc.integer({ min: 0, max: 2000 }),
  y: fc.integer({ min: 0, max: 2000 }),
});

const nodeTypeArb = fc.constantFrom(
  'media-ingest',
  'transcode',
  'ai-analysis',
  'data-output',
  'condition-check'
);

const categoryArb = fc.constantFrom('trigger', 'action', 'condition', 'transform', 'integration');

const executionPatternArb = fc.constantFrom('lambda', 'ecs_fargate', 'agentcore', 'human_approval');

const storeNodeArb = fc.record({
  id: fc.uuid(),
  type: fc.constant('aiNode'),
  position: positionArb,
  data: fc.record({
    type: nodeTypeArb,
    label: fc.string({ minLength: 1, maxLength: 50 }).filter((s) => /[a-zA-Z]/.test(s)),
    nodeType: nodeTypeArb,
    alias: fc.string({ minLength: 1, maxLength: 32 }).filter((s) => /^[a-z][a-z0-9_]*$/.test(s)),
    category: categoryArb,
    executionPattern: executionPatternArb,
    configuration: fc.constant({}),
    fieldValues: fc.constant({}),
  }),
}) as fc.Arbitrary<StoreNode>;

// Property Tests

describe('Pipeline Serializer Property Tests', () => {
  /**
   * **Pipeline Configuration Serialization Round-Trip**
   *
   * `deserialize(serialize(config))` produces equivalent configuration.
   * Node identities (instanceId, alias, nodeType, category, executionPattern)
   * and edge connections (source, target) are preserved.
   */
  describe('Serialization round-trip preserves configuration', () => {
    it('deserialize(serialize(nodes, edges)) preserves node identities', () => {
      fc.assert(
        fc.property(fc.array(storeNodeArb, { minLength: 1, maxLength: 10 }), (nodes) => {
          // Ensure unique IDs
          const uniqueNodes = nodes.reduce<StoreNode[]>((acc, n, i) => {
            const id = `node-${i}`;
            acc.push({ ...n, id });
            return acc;
          }, []);

          const payload = serializePipeline(uniqueNodes, []);
          const result = deserializePipeline(payload.configuration);

          // Same number of nodes
          expect(result.nodes.length).toBe(uniqueNodes.length);

          // Each node preserves identity
          for (let i = 0; i < uniqueNodes.length; i++) {
            const original = uniqueNodes[i];
            const restored = result.nodes.find((n) => n.id === original.id);
            expect(restored).toBeDefined();
            expect(restored!.data.nodeType).toBe(original.data.nodeType);
            expect(restored!.data.alias).toBe(original.data.alias);
            expect(restored!.data.category).toBe(original.data.category);
            expect(restored!.data.executionPattern).toBe(original.data.executionPattern);
          }
        }),
        { numRuns: 100 }
      );
    });

    it('deserialize(serialize(nodes, edges)) preserves edge connections', () => {
      fc.assert(
        fc.property(fc.integer({ min: 2, max: 6 }), (nodeCount) => {
          // Create nodes with unique IDs
          const nodes: StoreNode[] = Array.from({ length: nodeCount }, (_, i) => ({
            id: `node-${i}`,
            type: 'aiNode',
            position: { x: i * 200, y: 0 },
            data: {
              type: 'transcode',
              label: `Node ${i}`,
              nodeType: 'transcode',
              alias: `node_${i}`,
              category: 'action',
              executionPattern: 'lambda',
            },
          }));

          // Create a chain of edges
          const edges: Edge[] = Array.from({ length: nodeCount - 1 }, (_, i) => ({
            id: `edge-${i}`,
            source: `node-${i}`,
            target: `node-${i + 1}`,
            sourceHandle: 'output',
            targetHandle: 'input',
            data: { dataType: 'any' },
          }));

          const payload = serializePipeline(nodes, edges);
          const result = deserializePipeline(payload.configuration);

          // Same number of edges
          expect(result.edges.length).toBe(edges.length);

          // Each edge preserves source/target
          for (const originalEdge of edges) {
            const restored = result.edges.find((e) => e.id === originalEdge.id);
            expect(restored).toBeDefined();
            expect(restored!.source).toBe(originalEdge.source);
            expect(restored!.target).toBe(originalEdge.target);
          }
        }),
        { numRuns: 100 }
      );
    });

    it('deserialize(serialize(nodes, edges)) preserves node positions', () => {
      fc.assert(
        fc.property(fc.array(storeNodeArb, { minLength: 1, maxLength: 5 }), (nodes) => {
          const uniqueNodes = nodes.map((n, i) => ({ ...n, id: `node-${i}` }));

          const payload = serializePipeline(uniqueNodes, []);
          const result = deserializePipeline(payload.configuration);

          for (const original of uniqueNodes) {
            const restored = result.nodes.find((n) => n.id === original.id);
            expect(restored).toBeDefined();
            expect(restored!.position.x).toBe(original.position.x);
            expect(restored!.position.y).toBe(original.position.y);
          }
        }),
        { numRuns: 100 }
      );
    });
  });
});
