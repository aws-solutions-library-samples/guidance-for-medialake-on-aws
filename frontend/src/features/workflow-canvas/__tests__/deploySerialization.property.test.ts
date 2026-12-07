/**
 * Deploy Serialization Property Tests
 *
 * Property-based tests for the deploy-path pipeline serializer.
 *
 * **NodeConfig Round-Trip Preserves camelCase**
 *
 * These properties guard the in-memory serializer output:
 * - JSON round-trip (`JSON.parse(JSON.stringify(payload))`) is idempotent.
 * - Each serialized node exposes exactly the nine documented camelCase keys
 *   (`nodeType`, `instanceId`, `alias`, `category`, `executionPattern`,
 *   `configuration`, `position`, `version`, `label`) — no snake_case, no extra fields.
 *   Step settings (`retryPolicy`, `compute`, `note`, `faceOverrides`) appear only when set.
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import { serializePipeline, type StoreNode } from '../services/pipelineSerializer';

// Generators

const jsonSafePrimitive = fc.oneof(fc.boolean(), fc.integer(), fc.string(), fc.constant(null));

const jsonSafeDict = fc.dictionary(fc.string({ minLength: 1, maxLength: 10 }), jsonSafePrimitive, {
  maxKeys: 5,
});

const storeNodeArb: fc.Arbitrary<StoreNode> = fc.record({
  id: fc.uuid(),
  type: fc.constantFrom('aiNode', 'triggerNode'),
  position: fc.record({ x: fc.integer(), y: fc.integer() }),
  data: fc.record({
    type: fc.string({ minLength: 1 }),
    label: fc.string({ minLength: 1, maxLength: 50 }),
    nodeId: fc.option(fc.string({ minLength: 1 }), { nil: undefined }),
    version: fc.option(fc.string(), { nil: undefined }),
    nodeType: fc.option(fc.string({ minLength: 1 }), { nil: undefined }),
    alias: fc.option(fc.string(), { nil: undefined }),
    category: fc.option(fc.string(), { nil: undefined }),
    executionPattern: fc.option(fc.constantFrom('lambda', 'ecs_fargate'), {
      nil: undefined,
    }),
    configuration: fc.option(jsonSafeDict, { nil: undefined }),
    fieldValues: fc.option(jsonSafeDict, { nil: undefined }),
  }),
}) as fc.Arbitrary<StoreNode>;

const EXPECTED_NODE_KEYS = [
  'alias',
  'label',
  'category',
  'configuration',
  'executionPattern',
  'instanceId',
  'nodeType',
  'position',
  'version',
] as const;

// Property Tests

describe('Deploy Serialization Property Tests', () => {
  /**
   * **JSON Round-Trip Idempotence**
   *
   * `JSON.parse(JSON.stringify(payload))` deep-equals the original
   * `serializePipeline(...)` output — i.e. the serializer emits plain-data
   * JSON with no functions, `undefined` slots, or circular references that
   * would be lost on the wire.
   */
  it('serializePipeline output survives a JSON round-trip unchanged', () => {
    fc.assert(
      fc.property(storeNodeArb, (node) => {
        const payload = serializePipeline([node], [], undefined, { name: 'x' });
        const roundTripped = JSON.parse(JSON.stringify(payload));
        expect(roundTripped).toEqual(payload);
      }),
      { numRuns: 100 }
    );
  });

  /**
   * **NodeConfig Key-Set Invariant (camelCase)**
   *
   * Every serialized node exposes exactly the nine documented camelCase keys:
   * `nodeType`, `instanceId`, `alias`, `category`, `executionPattern`,
   * `configuration`, `position`, `version`. No snake_case fields, no stray
   * properties.
   */
  it('serialized node has only the nine documented camelCase keys', () => {
    fc.assert(
      fc.property(storeNodeArb, (node) => {
        const payload = serializePipeline([node], [], undefined, { name: 'x' });
        const keys = Object.keys(payload.configuration.nodes[0]).sort();
        expect(keys).toEqual([...EXPECTED_NODE_KEYS].sort());
      }),
      { numRuns: 100 }
    );
  });

  // Readable-failure anchor: pin the expected key set with a concrete example
  // so a test failure points at the exact nine keys without having to decode a
  // fast-check shrink.
  it('pins the expected camelCase NodeConfig key set', () => {
    const node: StoreNode = {
      id: 'n_pin_001',
      type: 'aiNode',
      position: { x: 0, y: 0 },
      data: {
        type: 'transcode',
        label: 'Transcode',
      },
    };
    const payload = serializePipeline([node], [], undefined, { name: 'x' });
    const keys = Object.keys(payload.configuration.nodes[0]).sort();
    expect(keys).toEqual([
      'alias',
      'category',
      'configuration',
      'executionPattern',
      'instanceId',
      'label',
      'nodeType',
      'position',
      'version',
    ]);
  });
});
