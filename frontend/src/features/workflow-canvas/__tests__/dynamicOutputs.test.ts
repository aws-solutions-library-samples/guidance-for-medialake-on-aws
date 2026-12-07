/**
 * Dynamic Output Engine Unit Tests
 *
 * Unit tests for the dynamic output recomputation logic covering
 * field_driven mode, count_driven mode, static outputs, disabled specs,
 * and edge removal when handles are deleted via the workflow store.
 */

import { describe, it, expect, beforeEach } from 'vitest';
import {
  recomputeDynamicOutputs,
  parseDynamicOutputSpec,
  type DynamicOutputSpec,
} from '../utils/dynamicOutputs';
import { useWorkflowStore } from '../store/workflowStore';

// Helpers

/** Creates a field_driven spec for conditional-branch style nodes (uses the ``cases`` field for backwards-compat with existing test data). */
function fieldDrivenSpec(overrides: Partial<DynamicOutputSpec> = {}): DynamicOutputSpec {
  return {
    enabled: true,
    mode: 'field_driven',
    sourceField: 'cases',
    outputTemplate: {
      namePrefix: 'case_',
      nameFrom: 'value',
      types: ['any'],
      labelFrom: 'label',
    },
    minOutputs: 0,
    maxOutputs: 20,
    staticOutputs: ['default'],
    ...overrides,
  };
}

/** Creates a count_driven spec for branch-style nodes. */
function countDrivenSpec(overrides: Partial<DynamicOutputSpec> = {}): DynamicOutputSpec {
  return {
    enabled: true,
    mode: 'count_driven',
    sourceField: 'branch_count',
    outputTemplate: {
      namePrefix: 'branch_',
      namePattern: 'branch_{index}',
      types: ['any'],
      labelPattern: 'Branch {index}',
    },
    minOutputs: 0,
    maxOutputs: 20,
    staticOutputs: [],
    ...overrides,
  };
}

// 1. field_driven mode

describe('field_driven mode', () => {
  it('returns empty outputs for an empty cases array', () => {
    const spec = fieldDrivenSpec();
    const outputs = recomputeDynamicOutputs(spec, { cases: [] });
    expect(outputs).toEqual([]);
  });

  it('generates one output with correct id and label for a single case', () => {
    const spec = fieldDrivenSpec();
    const outputs = recomputeDynamicOutputs(spec, {
      cases: [{ value: 'Success', label: 'On Success' }],
    });

    expect(outputs).toHaveLength(1);
    expect(outputs[0].id).toBe('case_success');
    expect(outputs[0].label).toBe('On Success');
    expect(outputs[0].matchValue).toBe('Success');
  });

  it('generates correct number of outputs for multiple cases', () => {
    const spec = fieldDrivenSpec();
    const cases = [
      { value: 'approved', label: 'Approved' },
      { value: 'rejected', label: 'Rejected' },
      { value: 'pending', label: 'Pending' },
    ];
    const outputs = recomputeDynamicOutputs(spec, { cases });

    expect(outputs).toHaveLength(3);
    expect(outputs[0].id).toBe('case_approved');
    expect(outputs[1].id).toBe('case_rejected');
    expect(outputs[2].id).toBe('case_pending');
  });

  it('clamps outputs to maxOutputs when cases exceed the limit', () => {
    const spec = fieldDrivenSpec({ maxOutputs: 3 });
    const cases = Array.from({ length: 10 }, (_, i) => ({
      value: `case${i}`,
      label: `Case ${i}`,
    }));
    const outputs = recomputeDynamicOutputs(spec, { cases });

    expect(outputs).toHaveLength(3);
  });

  it('skips cases with missing value field', () => {
    const spec = fieldDrivenSpec();
    const cases = [
      { value: 'valid', label: 'Valid Case' },
      { label: 'No Value' },
      { value: '', label: 'Empty Value' },
      { value: 'another', label: 'Another Valid' },
    ];
    const outputs = recomputeDynamicOutputs(spec, { cases });

    // Only items with a non-empty value should produce outputs
    expect(outputs).toHaveLength(2);
    expect(outputs[0].id).toBe('case_valid');
    expect(outputs[1].id).toBe('case_another');
  });

  it('returns empty outputs when source field is not an array', () => {
    const spec = fieldDrivenSpec();
    expect(recomputeDynamicOutputs(spec, { cases: 'not-an-array' })).toEqual([]);
    expect(recomputeDynamicOutputs(spec, { cases: 42 })).toEqual([]);
    expect(recomputeDynamicOutputs(spec, { cases: null })).toEqual([]);
    expect(recomputeDynamicOutputs(spec, {})).toEqual([]);
  });

  it('skips non-object items in the cases array', () => {
    const spec = fieldDrivenSpec();
    const cases = ['just-a-string', 42, null, { value: 'valid', label: 'Valid' }];
    const outputs = recomputeDynamicOutputs(spec, { cases });

    expect(outputs).toHaveLength(1);
    expect(outputs[0].id).toBe('case_valid');
  });

  it('sanitizes handle IDs to lowercase with special chars replaced', () => {
    const spec = fieldDrivenSpec();
    const cases = [{ value: 'Hello World!', label: 'Test' }];
    const outputs = recomputeDynamicOutputs(spec, { cases });

    expect(outputs).toHaveLength(1);
    // "Hello World!" → lowercase → "hello world!" → replace non-alnum → "hello_world_"
    // → trim trailing underscore → "hello_world"
    expect(outputs[0].id).toBe('case_hello_world');
  });
});

// 2. count_driven mode

describe('count_driven mode', () => {
  it('returns empty outputs for count of 0', () => {
    const spec = countDrivenSpec();
    const outputs = recomputeDynamicOutputs(spec, { branch_count: 0 });
    expect(outputs).toEqual([]);
  });

  it('generates three outputs with correct ids for count of 3', () => {
    const spec = countDrivenSpec();
    const outputs = recomputeDynamicOutputs(spec, { branch_count: 3 });

    expect(outputs).toHaveLength(3);
    expect(outputs[0]).toEqual({ id: 'branch_1', label: 'Branch 1', matchValue: '1' });
    expect(outputs[1]).toEqual({ id: 'branch_2', label: 'Branch 2', matchValue: '2' });
    expect(outputs[2]).toEqual({ id: 'branch_3', label: 'Branch 3', matchValue: '3' });
  });

  it('clamps outputs to maxOutputs when count exceeds the limit', () => {
    const spec = countDrivenSpec({ maxOutputs: 5 });
    const outputs = recomputeDynamicOutputs(spec, { branch_count: 50 });

    expect(outputs).toHaveLength(5);
    expect(outputs[4].id).toBe('branch_5');
  });

  it('returns empty outputs for negative count', () => {
    const spec = countDrivenSpec();
    const outputs = recomputeDynamicOutputs(spec, { branch_count: -5 });
    expect(outputs).toEqual([]);
  });

  it('returns empty outputs for non-numeric source value', () => {
    const spec = countDrivenSpec();
    expect(recomputeDynamicOutputs(spec, { branch_count: 'abc' })).toEqual([]);
    expect(recomputeDynamicOutputs(spec, { branch_count: null })).toEqual([]);
    expect(recomputeDynamicOutputs(spec, { branch_count: undefined })).toEqual([]);
    expect(recomputeDynamicOutputs(spec, {})).toEqual([]);
  });

  it('handles numeric string source value by coercing to number', () => {
    const spec = countDrivenSpec();
    const outputs = recomputeDynamicOutputs(spec, { branch_count: '3' });

    expect(outputs).toHaveLength(3);
    expect(outputs[0].id).toBe('branch_1');
  });
});

// 3. Static outputs preservation

describe('static outputs preservation', () => {
  /**
   * Static outputs (e.g., "default") are defined in spec.staticOutputs and
   * are handled separately by the node config — they should NOT appear in
   * the dynamic output array returned by recomputeDynamicOutputs.
   */
  it('does not include static outputs in the dynamic output array (field_driven)', () => {
    const spec = fieldDrivenSpec({ staticOutputs: ['default'] });
    const cases = [{ value: 'branch_a', label: 'Branch A' }];
    const outputs = recomputeDynamicOutputs(spec, { cases });

    const outputIds = outputs.map((o) => o.id);
    expect(outputIds).not.toContain('default');
    expect(outputs).toHaveLength(1);
    expect(outputs[0].id).toBe('case_branch_a');
  });

  it('does not include static outputs in the dynamic output array (count_driven)', () => {
    const spec = countDrivenSpec({ staticOutputs: ['fallback'] });
    const outputs = recomputeDynamicOutputs(spec, { branch_count: 2 });

    const outputIds = outputs.map((o) => o.id);
    expect(outputIds).not.toContain('fallback');
    expect(outputs).toHaveLength(2);
  });
});

// 4. Disabled spec

describe('disabled spec', () => {
  it('returns empty array when spec is disabled (field_driven)', () => {
    const spec = fieldDrivenSpec({ enabled: false });
    const cases = [
      { value: 'a', label: 'A' },
      { value: 'b', label: 'B' },
    ];
    const outputs = recomputeDynamicOutputs(spec, { cases });
    expect(outputs).toEqual([]);
  });

  it('returns empty array when spec is disabled (count_driven)', () => {
    const spec = countDrivenSpec({ enabled: false });
    const outputs = recomputeDynamicOutputs(spec, { branch_count: 5 });
    expect(outputs).toEqual([]);
  });
});

// 5. Edge removal when handles are deleted (via workflow store)

describe('edge removal when dynamic handles are deleted', () => {
  /**
   * When dynamic output handles are removed due to a field configuration
   * change, the workflow store should automatically remove all edges
   * connected to the deleted handles.
   */
  beforeEach(() => {
    // Reset the store to a clean state before each test
    useWorkflowStore.setState({
      nodes: [],
      edges: [],
      selectedNodeIds: [],
      lastSavedSnapshot: null,
      isDirty: false,
    });
  });

  it('removes edges connected to deleted dynamic output handles', () => {
    const nodeId = 'switch-node-1';
    const targetNodeId = 'target-node-1';

    const spec = fieldDrivenSpec();

    // Set up initial state: a switch node with two dynamic outputs and edges
    useWorkflowStore.setState({
      nodes: [
        {
          id: nodeId,
          type: 'aiNode',
          position: { x: 0, y: 0 },
          data: {
            nodeId: 'conditional-branch',
            version: 'v1.0.0',
            type: 'conditional-branch',
            label: 'Conditional Branch',
            config: {
              type: 'conditional-branch',
              label: 'Conditional Branch',
              category: 'Logic',
              color: '#6366f1',
              icon: 'git-branch',
              description: '',
              fields: [],
              inputs: [{ id: 'input', type: 'input', label: 'Input', dataTypes: ['any'] }],
              outputs: [{ id: 'default', type: 'output', label: 'Default', dataTypes: ['any'] }],
              dynamicOutputs: true,
              dynamicOutputSpec: spec,
            },
            fieldValues: {
              cases: [
                { value: 'approved', label: 'Approved' },
                { value: 'rejected', label: 'Rejected' },
              ],
            },
            status: 'idle',
            dynamicOutputs: [
              { id: 'case_approved', label: 'Approved', matchValue: 'approved' },
              { id: 'case_rejected', label: 'Rejected', matchValue: 'rejected' },
            ],
          },
        },
        {
          id: targetNodeId,
          type: 'aiNode',
          position: { x: 300, y: 0 },
          data: {
            nodeId: 'some-node',
            version: 'v1.0.0',
            type: 'some-node',
            label: 'Target',
            config: {
              type: 'some-node',
              label: 'Target',
              category: 'Data',
              color: '#22c55e',
              icon: 'box',
              description: '',
              fields: [],
              inputs: [{ id: 'input', type: 'input', label: 'Input', dataTypes: ['any'] }],
              outputs: [],
              dynamicOutputs: false,
            },
            fieldValues: {},
            status: 'idle',
          },
        },
      ],
      edges: [
        {
          id: 'edge-1',
          source: nodeId,
          target: targetNodeId,
          sourceHandle: 'case_approved',
          targetHandle: 'input',
        },
        {
          id: 'edge-2',
          source: nodeId,
          target: targetNodeId,
          sourceHandle: 'case_rejected',
          targetHandle: 'input',
        },
        {
          id: 'edge-3',
          source: nodeId,
          target: targetNodeId,
          sourceHandle: 'default',
          targetHandle: 'input',
        },
      ],
    });

    // Now update fieldValues to remove the "rejected" case
    const { actions } = useWorkflowStore.getState();
    actions.updateNodeData(nodeId, {
      fieldValues: {
        cases: [{ value: 'approved', label: 'Approved' }],
      },
    });

    const state = useWorkflowStore.getState();

    // The "case_rejected" handle was removed, so edge-2 should be gone
    const edgeIds = state.edges.map((e) => e.id);
    expect(edgeIds).toContain('edge-1'); // case_approved still exists
    expect(edgeIds).not.toContain('edge-2'); // case_rejected was removed
    expect(edgeIds).toContain('edge-3'); // default (static) is unaffected

    // Dynamic outputs should now only have one entry
    const updatedNode = state.nodes.find((n) => n.id === nodeId);
    expect(updatedNode?.data.dynamicOutputs).toHaveLength(1);
    expect(updatedNode?.data.dynamicOutputs?.[0].id).toBe('case_approved');
  });

  it('preserves all edges when no handles are deleted', () => {
    const nodeId = 'switch-node-2';
    const targetNodeId = 'target-node-2';

    const spec = fieldDrivenSpec();

    useWorkflowStore.setState({
      nodes: [
        {
          id: nodeId,
          type: 'aiNode',
          position: { x: 0, y: 0 },
          data: {
            nodeId: 'conditional-branch',
            version: 'v1.0.0',
            type: 'conditional-branch',
            label: 'Conditional Branch',
            config: {
              type: 'conditional-branch',
              label: 'Conditional Branch',
              category: 'Logic',
              color: '#6366f1',
              icon: 'git-branch',
              description: '',
              fields: [],
              inputs: [{ id: 'input', type: 'input', label: 'Input', dataTypes: ['any'] }],
              outputs: [{ id: 'default', type: 'output', label: 'Default', dataTypes: ['any'] }],
              dynamicOutputs: true,
              dynamicOutputSpec: spec,
            },
            fieldValues: {
              cases: [{ value: 'alpha', label: 'Alpha' }],
            },
            status: 'idle',
            dynamicOutputs: [{ id: 'case_alpha', label: 'Alpha', matchValue: 'alpha' }],
          },
        },
        {
          id: targetNodeId,
          type: 'aiNode',
          position: { x: 300, y: 0 },
          data: {
            nodeId: 'some-node',
            version: 'v1.0.0',
            type: 'some-node',
            label: 'Target',
            config: {
              type: 'some-node',
              label: 'Target',
              category: 'Data',
              color: '#22c55e',
              icon: 'box',
              description: '',
              fields: [],
              inputs: [{ id: 'input', type: 'input', label: 'Input', dataTypes: ['any'] }],
              outputs: [],
              dynamicOutputs: false,
            },
            fieldValues: {},
            status: 'idle',
          },
        },
      ],
      edges: [
        {
          id: 'edge-a',
          source: nodeId,
          target: targetNodeId,
          sourceHandle: 'case_alpha',
          targetHandle: 'input',
        },
      ],
    });

    // Update with the same cases plus a new one — no deletions
    const { actions } = useWorkflowStore.getState();
    actions.updateNodeData(nodeId, {
      fieldValues: {
        cases: [
          { value: 'alpha', label: 'Alpha' },
          { value: 'beta', label: 'Beta' },
        ],
      },
    });

    const state = useWorkflowStore.getState();
    expect(state.edges).toHaveLength(1);
    expect(state.edges[0].id).toBe('edge-a');

    const updatedNode = state.nodes.find((n) => n.id === nodeId);
    expect(updatedNode?.data.dynamicOutputs).toHaveLength(2);
  });

  it('removes all edges when all dynamic handles are deleted', () => {
    const nodeId = 'switch-node-3';
    const targetNodeId = 'target-node-3';

    const spec = fieldDrivenSpec();

    useWorkflowStore.setState({
      nodes: [
        {
          id: nodeId,
          type: 'aiNode',
          position: { x: 0, y: 0 },
          data: {
            nodeId: 'conditional-branch',
            version: 'v1.0.0',
            type: 'conditional-branch',
            label: 'Conditional Branch',
            config: {
              type: 'conditional-branch',
              label: 'Conditional Branch',
              category: 'Logic',
              color: '#6366f1',
              icon: 'git-branch',
              description: '',
              fields: [],
              inputs: [{ id: 'input', type: 'input', label: 'Input', dataTypes: ['any'] }],
              outputs: [{ id: 'default', type: 'output', label: 'Default', dataTypes: ['any'] }],
              dynamicOutputs: true,
              dynamicOutputSpec: spec,
            },
            fieldValues: {
              cases: [
                { value: 'x', label: 'X' },
                { value: 'y', label: 'Y' },
              ],
            },
            status: 'idle',
            dynamicOutputs: [
              { id: 'case_x', label: 'X', matchValue: 'x' },
              { id: 'case_y', label: 'Y', matchValue: 'y' },
            ],
          },
        },
        {
          id: targetNodeId,
          type: 'aiNode',
          position: { x: 300, y: 0 },
          data: {
            nodeId: 'some-node',
            version: 'v1.0.0',
            type: 'some-node',
            label: 'Target',
            config: {
              type: 'some-node',
              label: 'Target',
              category: 'Data',
              color: '#22c55e',
              icon: 'box',
              description: '',
              fields: [],
              inputs: [{ id: 'input', type: 'input', label: 'Input', dataTypes: ['any'] }],
              outputs: [],
              dynamicOutputs: false,
            },
            fieldValues: {},
            status: 'idle',
          },
        },
      ],
      edges: [
        {
          id: 'edge-x',
          source: nodeId,
          target: targetNodeId,
          sourceHandle: 'case_x',
          targetHandle: 'input',
        },
        {
          id: 'edge-y',
          source: nodeId,
          target: targetNodeId,
          sourceHandle: 'case_y',
          targetHandle: 'input',
        },
        {
          id: 'edge-default',
          source: nodeId,
          target: targetNodeId,
          sourceHandle: 'default',
          targetHandle: 'input',
        },
      ],
    });

    // Clear all cases — all dynamic handles removed
    const { actions } = useWorkflowStore.getState();
    actions.updateNodeData(nodeId, {
      fieldValues: { cases: [] },
    });

    const state = useWorkflowStore.getState();

    // Dynamic handle edges should be removed, static "default" edge preserved
    const edgeIds = state.edges.map((e) => e.id);
    expect(edgeIds).not.toContain('edge-x');
    expect(edgeIds).not.toContain('edge-y');
    expect(edgeIds).toContain('edge-default');

    const updatedNode = state.nodes.find((n) => n.id === nodeId);
    expect(updatedNode?.data.dynamicOutputs).toEqual([]);
  });
});

// parseDynamicOutputSpec — catalog passthrough dict (snake or camel case)

describe('parseDynamicOutputSpec', () => {
  it('parses the snake_case spec returned by the catalog (conditional-branch)', () => {
    const raw = {
      enabled: true,
      mode: 'field_driven',
      source_field: 'branches',
      output_template: {
        name_prefix: 'branch_',
        name_from: 'id',
        types: ['any'],
        label_from: 'label',
      },
      min_outputs: 1,
      max_outputs: 20,
      static_outputs: ['default'],
    };
    const spec = parseDynamicOutputSpec(raw);
    expect(spec).toEqual({
      enabled: true,
      mode: 'field_driven',
      sourceField: 'branches',
      outputTemplate: {
        namePrefix: 'branch_',
        nameFrom: 'id',
        namePattern: undefined,
        types: ['any'],
        labelFrom: 'label',
        labelPattern: undefined,
      },
      minOutputs: 1,
      maxOutputs: 20,
      staticOutputs: ['default'],
    });
  });

  it('also accepts an already-camelCase spec', () => {
    const spec = parseDynamicOutputSpec({
      enabled: true,
      mode: 'field_driven',
      sourceField: 'branches',
      outputTemplate: { namePrefix: 'branch_', nameFrom: 'id', types: ['any'], labelFrom: 'label' },
      minOutputs: 1,
      maxOutputs: 20,
      staticOutputs: ['default'],
    });
    expect(spec?.sourceField).toBe('branches');
    expect(spec?.outputTemplate.namePrefix).toBe('branch_');
    expect(spec?.staticOutputs).toEqual(['default']);
  });

  it('returns undefined when absent, disabled, or missing output_template', () => {
    expect(parseDynamicOutputSpec(undefined)).toBeUndefined();
    expect(parseDynamicOutputSpec(null)).toBeUndefined();
    expect(parseDynamicOutputSpec({})).toBeUndefined();
    expect(parseDynamicOutputSpec({ enabled: false, output_template: {} })).toBeUndefined();
    expect(parseDynamicOutputSpec({ enabled: true })).toBeUndefined();
  });

  it('feeds recomputeDynamicOutputs to produce branch_<id> handles', () => {
    const spec = parseDynamicOutputSpec({
      enabled: true,
      mode: 'field_driven',
      source_field: 'branches',
      output_template: {
        name_prefix: 'branch_',
        name_from: 'id',
        types: ['any'],
        label_from: 'label',
      },
      min_outputs: 1,
      max_outputs: 20,
      static_outputs: ['default'],
    }) as DynamicOutputSpec;
    const outputs = recomputeDynamicOutputs(spec, {
      branches: [
        { id: 'hot', label: 'Hot' },
        { id: 'cold', label: 'Cold' },
      ],
    });
    const ids = outputs.map((o) => o.id);
    expect(ids).toContain('branch_hot');
    expect(ids).toContain('branch_cold');
    expect(ids).not.toContain('default');
  });
});
