/**
 * Node Palette Category Grouping Property Tests
 *
 * Property-based tests for the groupNodesByCategory function.
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import { groupNodesByCategory } from '../utils/groupNodesByCategory';
import type { NodeSummary, NodeCategory } from '../api/nodeTypes';

// Constants

const ALL_CATEGORIES: NodeCategory[] = [
  'trigger',
  'media_processing',
  'content_analysis',
  'content_generation',
  'data_transformation',
  'review',
  'entities',
  'asset_operations',
  'collections',
  'third_party_integration',
  'flow',
];

// Generators

const categoryArb: fc.Arbitrary<NodeCategory> = fc.constantFrom(...ALL_CATEGORIES);

const nodeSummaryArb: fc.Arbitrary<NodeSummary> = fc.record({
  nodeId: fc.string({ minLength: 1, maxLength: 30 }).filter((s) => /^[a-z][a-z0-9-]*$/.test(s)),
  category: categoryArb,
  title: fc.string({ minLength: 1, maxLength: 50 }),
  description: fc.string({ maxLength: 100 }),
  icon: fc.string({ minLength: 1, maxLength: 20 }),
  latestVersion: fc.constant('v1.0.0'),
  deprecated: fc.boolean(),
  deprecationMessage: fc.option(fc.string({ maxLength: 50 }), { nil: null }),
  executionPattern: fc.constantFrom(
    'lambda',
    'ecs_fargate',
    'agentcore',
    'task_token',
    'eventbridge'
  ),
  tags: fc.array(fc.string({ minLength: 1, maxLength: 15 }), { maxLength: 5 }),
  updatedAt: fc.constant('2025-01-01T00:00:00Z'),
});

const nodeSummariesArb = fc.array(nodeSummaryArb, { minLength: 0, maxLength: 30 });

// Property Tests

describe('Node Palette Category Grouping Property Tests', () => {
  /**
   * **Node palette category grouping**
   *
   * For any set of node summaries, grouping produces buckets where each node
   * appears in exactly one bucket matching its category, ordered correctly.
   */
  describe('Node palette category grouping', () => {
    it('every node appears in exactly one bucket', () => {
      fc.assert(
        fc.property(nodeSummariesArb, (nodes) => {
          const grouped = groupNodesByCategory(nodes);

          // Collect all nodes from all buckets
          const allGroupedNodes = grouped.flatMap((g) => g.nodes);

          // Total count must match input
          expect(allGroupedNodes.length).toBe(nodes.length);

          // Each input node must appear exactly once across all buckets
          for (const node of nodes) {
            const occurrences = allGroupedNodes.filter((n) => n === node);
            expect(occurrences.length).toBe(1);
          }
        }),
        { numRuns: 200 }
      );
    });

    it('each node bucket matches its category', () => {
      fc.assert(
        fc.property(nodeSummariesArb, (nodes) => {
          const grouped = groupNodesByCategory(nodes);

          for (const bucket of grouped) {
            for (const node of bucket.nodes) {
              expect(node.category).toBe(bucket.category);
            }
          }
        }),
        { numRuns: 200 }
      );
    });

    it('buckets are ordered according to CATEGORY_DISPLAY_ORDER', () => {
      fc.assert(
        fc.property(nodeSummariesArb, (nodes) => {
          const grouped = groupNodesByCategory(nodes);
          const bucketCategories = grouped.map((g) => g.category);

          // Each bucket category must appear in the expected order
          for (let i = 1; i < bucketCategories.length; i++) {
            const prevIndex = ALL_CATEGORIES.indexOf(bucketCategories[i - 1]);
            const currIndex = ALL_CATEGORIES.indexOf(bucketCategories[i]);
            expect(prevIndex).toBeLessThan(currIndex);
          }
        }),
        { numRuns: 200 }
      );
    });

    it('no empty buckets are produced', () => {
      fc.assert(
        fc.property(nodeSummariesArb, (nodes) => {
          const grouped = groupNodesByCategory(nodes);

          for (const bucket of grouped) {
            expect(bucket.nodes.length).toBeGreaterThan(0);
          }

          // Only categories present in input should appear
          const inputCategories = new Set(nodes.map((n) => n.category));
          const bucketCategories = new Set(grouped.map((g) => g.category));
          expect(bucketCategories.size).toBe(inputCategories.size);

          for (const cat of bucketCategories) {
            expect(inputCategories.has(cat)).toBe(true);
          }
        }),
        { numRuns: 200 }
      );
    });

    it('empty input produces empty output', () => {
      const grouped = groupNodesByCategory([]);
      expect(grouped).toEqual([]);
    });
  });
});
