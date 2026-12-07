/**
 * Edit Route Loading Behavior Tests
 *
 * Unit tests verifying that loading a pipeline via the edit route
 * correctly deserializes the configuration and populates the workflow store.
 *
 * Tests the integration between deserializePipeline, the workflow store,
 * and the loadPipeline flow used by WorkflowCanvas when a pipelineId is provided.
 */

import { describe, it, expect, beforeEach } from 'vitest';
import { deserializePipeline } from '../services/pipelineSerializer';
import { useWorkflowStore } from '../store';
import type { PipelineConfiguration } from '@/features/pipelines/types';

// Test Fixtures

/**
 * Realistic in-memory pipeline configuration (camelCase `PipelineConfiguration`)
 * as consumed by `deserializePipeline`. This is the shape the API returns for
 * `pipeline.configuration` — the config blob is stored/round-tripped verbatim
 * from `serializePipeline`'s camelCase output (no snake_case wire conversion
 * happens on this path). The step's display name is the node's `label`;
 * `__nodeId` pins the catalog node id.
 */
const createSampleWireConfig = (): PipelineConfiguration => ({
  nodes: [
    {
      instanceId: 'node-ingest-001',
      nodeType: 'media-ingest',
      alias: 'ingest_media',
      label: 'Ingest Media',
      category: 'trigger',
      executionPattern: 'lambda',
      position: { x: 120, y: 340 },
      configuration: {
        bucket: 'media-uploads',
        format: 'mp4',
        __nodeId: 'media-ingest',
      },
      version: 'v1.2.0',
    },
    {
      instanceId: 'node-transcode-002',
      nodeType: 'transcode',
      label: 'Transcode Video',
      alias: 'transcode_video',
      category: 'action',
      executionPattern: 'ecs_fargate',
      position: { x: 450, y: 340 },
      configuration: {
        outputFormat: 'hls',
        quality: 'high',
        __nodeId: 'transcode',
      },
      version: 'v2.0.0',
    },
    {
      instanceId: 'node-output-003',
      nodeType: 'data-output',
      label: 'Output to CDN',
      alias: 'output_cdn',
      category: 'action',
      executionPattern: 'lambda',
      position: { x: 780, y: 340 },
      configuration: {
        destination: 'cdn-bucket',
        __nodeId: 'data-output',
      },
      version: 'v1.0.0',
    },
  ],
  edges: [
    {
      id: 'edge-001',
      source: 'node-ingest-001',
      target: 'node-transcode-002',
      sourceHandle: 'output',
      targetHandle: 'input',
      dataType: 'video',
    },
    {
      id: 'edge-002',
      source: 'node-transcode-002',
      target: 'node-output-003',
      sourceHandle: 'output',
      targetHandle: 'input',
      dataType: 'video',
    },
  ],
  // As GET returns them: `identity` (null on most pipelines) and, on older rows,
  // `autoStart` ride along, and the request model refuses both on write.
  settings: {
    maxConcurrentExecutions: 3,
    retryAttempts: 1,
    timeout: 900,
    identity: null,
    autoStart: false,
  },
});

const SAMPLE_PIPELINE_NAME = 'Video Processing Pipeline';

// Tests

describe('Edit Route Loading Behavior', () => {
  beforeEach(() => {
    // Reset the workflow store to initial state before each test
    useWorkflowStore.getState().actions.resetWorkflow();
  });

  // Pipeline fetch triggers deserialization
  describe('loadPipeline triggers deserialization (Req 8.2)', () => {
    it('deserializePipeline produces nodes from wire-format configuration', () => {
      const wireConfig = createSampleWireConfig();
      const { nodes, edges, settings } = deserializePipeline(wireConfig);

      // All 3 nodes deserialized
      expect(nodes).toHaveLength(3);
      // All 2 edges deserialized
      expect(edges).toHaveLength(2);
      // Settings preserved, as the writable subset
      expect(settings).toEqual({ maxConcurrentExecutions: 3, retryAttempts: 1, timeout: 900 });
    });

    it('populates the workflow store when loadPipeline logic is executed', () => {
      const wireConfig = createSampleWireConfig();

      // Simulate what usePipelineApi.loadPipeline() does:
      // 1. Deserialize the configuration
      const { nodes, edges } = deserializePipeline(wireConfig);

      // 2. Populate the store
      const actions = useWorkflowStore.getState().actions;
      actions.setNodes(nodes as Parameters<typeof actions.setNodes>[0]);
      actions.setEdges(edges);
      actions.setWorkflowName(SAMPLE_PIPELINE_NAME);

      // 3. Verify store was populated
      const state = useWorkflowStore.getState();
      expect(state.nodes).toHaveLength(3);
      expect(state.edges).toHaveLength(2);
    });

    it('store nodes match deserialized output after loading', () => {
      const wireConfig = createSampleWireConfig();
      const { nodes, edges } = deserializePipeline(wireConfig);

      const actions = useWorkflowStore.getState().actions;
      actions.setNodes(nodes as Parameters<typeof actions.setNodes>[0]);
      actions.setEdges(edges);

      const state = useWorkflowStore.getState();

      // Each store node should have the same id as the deserialized node
      for (const deserialized of nodes) {
        const storeNode = state.nodes.find((n) => n.id === deserialized.id);
        expect(storeNode).toBeDefined();
      }
    });
  });

  // Deserialized nodes render at correct positions
  describe('deserialized nodes have correct positions (Req 8.3)', () => {
    it('each node position matches the wire-format position exactly', () => {
      const wireConfig = createSampleWireConfig();
      const { nodes } = deserializePipeline(wireConfig);

      const actions = useWorkflowStore.getState().actions;
      actions.setNodes(nodes as Parameters<typeof actions.setNodes>[0]);

      const state = useWorkflowStore.getState();

      // Verify positions match the wire config
      const expectedPositions: Record<string, { x: number; y: number }> = {
        'node-ingest-001': { x: 120, y: 340 },
        'node-transcode-002': { x: 450, y: 340 },
        'node-output-003': { x: 780, y: 340 },
      };

      for (const [nodeId, expectedPos] of Object.entries(expectedPositions)) {
        const storeNode = state.nodes.find((n) => n.id === nodeId);
        expect(storeNode).toBeDefined();
        expect(storeNode!.position).toEqual(expectedPos);
      }
    });

    it('nodes with different Y positions are preserved', () => {
      const wireConfig: PipelineConfiguration = {
        nodes: [
          {
            instanceId: 'top-node',
            nodeType: 'ai-analysis',
            alias: 'top',
            category: 'action',
            executionPattern: 'lambda',
            position: { x: 200, y: 50 },
            configuration: { label: 'Top Node', __nodeId: 'ai-analysis' },
            version: 'v1.0.0',
          },
          {
            instanceId: 'bottom-node',
            nodeType: 'data-output',
            alias: 'bottom',
            category: 'action',
            executionPattern: 'lambda',
            position: { x: 200, y: 600 },
            configuration: { label: 'Bottom Node', __nodeId: 'data-output' },
            version: 'v1.0.0',
          },
        ],
        edges: [],
        settings: {},
      };

      const { nodes } = deserializePipeline(wireConfig);
      const actions = useWorkflowStore.getState().actions;
      actions.setNodes(nodes as Parameters<typeof actions.setNodes>[0]);

      const state = useWorkflowStore.getState();
      const topNode = state.nodes.find((n) => n.id === 'top-node');
      const bottomNode = state.nodes.find((n) => n.id === 'bottom-node');

      expect(topNode!.position).toEqual({ x: 200, y: 50 });
      expect(bottomNode!.position).toEqual({ x: 200, y: 600 });
    });

    it('handles zero-position nodes correctly', () => {
      const wireConfig: PipelineConfiguration = {
        nodes: [
          {
            instanceId: 'origin-node',
            nodeType: 'media-ingest',
            alias: 'origin',
            category: 'trigger',
            executionPattern: 'lambda',
            position: { x: 0, y: 0 },
            configuration: { label: 'Origin', __nodeId: 'media-ingest' },
          },
        ],
        edges: [],
        settings: {},
      };

      const { nodes } = deserializePipeline(wireConfig);
      const actions = useWorkflowStore.getState().actions;
      actions.setNodes(nodes as Parameters<typeof actions.setNodes>[0]);

      const state = useWorkflowStore.getState();
      expect(state.nodes[0].position).toEqual({ x: 0, y: 0 });
    });
  });

  // Pipeline name populates the header
  describe('pipeline name populates the header (Req 8.4)', () => {
    it('setWorkflowName updates the store metadata name', () => {
      const actions = useWorkflowStore.getState().actions;
      actions.setWorkflowName(SAMPLE_PIPELINE_NAME);

      const state = useWorkflowStore.getState();
      expect(state.metadata.name).toBe(SAMPLE_PIPELINE_NAME);
    });

    it('pipeline name is set during the full load flow', () => {
      const wireConfig = createSampleWireConfig();
      const { nodes, edges } = deserializePipeline(wireConfig);

      // Simulate the full loadPipeline flow
      const actions = useWorkflowStore.getState().actions;
      actions.setNodes(nodes as Parameters<typeof actions.setNodes>[0]);
      actions.setEdges(edges);
      actions.setWorkflowName(SAMPLE_PIPELINE_NAME);

      const state = useWorkflowStore.getState();
      expect(state.metadata.name).toBe(SAMPLE_PIPELINE_NAME);
      // Verify it replaced the default name
      expect(state.metadata.name).not.toBe('Untitled Workflow');
    });

    it('empty pipeline name is handled gracefully', () => {
      const actions = useWorkflowStore.getState().actions;
      actions.setWorkflowName('');

      const state = useWorkflowStore.getState();
      expect(state.metadata.name).toBe('');
    });

    it('pipeline name with special characters is preserved', () => {
      const specialName = 'My Pipeline (v2) — Production & Staging';
      const actions = useWorkflowStore.getState().actions;
      actions.setWorkflowName(specialName);

      const state = useWorkflowStore.getState();
      expect(state.metadata.name).toBe(specialName);
    });
  });

  // Integration: Full load pipeline flow
  describe('full load pipeline integration', () => {
    it('complete load flow populates store with all pipeline data', () => {
      const wireConfig = createSampleWireConfig();

      // Simulate the exact sequence from usePipelineApi.loadPipeline()
      const { nodes, edges, settings } = deserializePipeline(wireConfig);
      const actions = useWorkflowStore.getState().actions;
      actions.setNodes(nodes as Parameters<typeof actions.setNodes>[0]);
      actions.setEdges(edges);
      actions.setWorkflowName(SAMPLE_PIPELINE_NAME);

      const state = useWorkflowStore.getState();

      // Nodes
      expect(state.nodes).toHaveLength(3);
      expect(state.nodes.map((n) => n.id)).toEqual([
        'node-ingest-001',
        'node-transcode-002',
        'node-output-003',
      ]);

      // Edges
      expect(state.edges).toHaveLength(2);
      expect(state.edges.map((e) => e.id)).toEqual(['edge-001', 'edge-002']);

      // Name
      expect(state.metadata.name).toBe(SAMPLE_PIPELINE_NAME);

      // Settings returned from deserialize
      expect(settings).toEqual({ maxConcurrentExecutions: 3, retryAttempts: 1, timeout: 900 });
    });

    it('loading replaces any existing canvas state', () => {
      const actions = useWorkflowStore.getState().actions;

      // Pre-populate store with some existing data
      actions.setWorkflowName('Old Pipeline');
      actions.setNodes([
        {
          id: 'old-node',
          type: 'aiNode',
          position: { x: 0, y: 0 },
          data: {
            type: 'old-type',
            label: 'Old Node',
            config: {} as never,
            fieldValues: {},
            status: 'idle',
          },
        },
      ] as unknown as Parameters<typeof actions.setNodes>[0]);

      // Now load a new pipeline
      const wireConfig = createSampleWireConfig();
      const { nodes, edges } = deserializePipeline(wireConfig);
      actions.setNodes(nodes as Parameters<typeof actions.setNodes>[0]);
      actions.setEdges(edges);
      actions.setWorkflowName(SAMPLE_PIPELINE_NAME);

      const state = useWorkflowStore.getState();

      // Old data should be replaced
      expect(state.nodes).toHaveLength(3);
      expect(state.nodes.find((n) => n.id === 'old-node')).toBeUndefined();
      expect(state.metadata.name).toBe(SAMPLE_PIPELINE_NAME);
    });

    it('node data fields are correctly mapped from wire format', () => {
      const wireConfig = createSampleWireConfig();
      const { nodes } = deserializePipeline(wireConfig);

      const actions = useWorkflowStore.getState().actions;
      actions.setNodes(nodes as Parameters<typeof actions.setNodes>[0]);

      const state = useWorkflowStore.getState();
      const ingestNode = state.nodes.find((n) => n.id === 'node-ingest-001');

      expect(ingestNode).toBeDefined();
      expect(ingestNode!.data).toMatchObject({
        nodeId: 'media-ingest',
        version: 'v1.2.0',
        type: 'media-ingest',
        label: 'Ingest Media',
        nodeType: 'media-ingest',
        alias: 'ingest_media',
        category: 'trigger',
        executionPattern: 'lambda',
      });

      // User config fields preserved, internal keys stripped
      expect(ingestNode!.data.fieldValues).toEqual({
        bucket: 'media-uploads',
        format: 'mp4',
      });
      expect(ingestNode!.data.fieldValues).not.toHaveProperty('__label');
      expect(ingestNode!.data.fieldValues).not.toHaveProperty('__nodeId');
    });
  });
});
