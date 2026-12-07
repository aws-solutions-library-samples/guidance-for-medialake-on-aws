/**
 * Deploy Serialization Unit Tests
 *
 * Verifies that the deploy path uses the unified `serializePipeline()` serializer
 * and that no ad-hoc serialization logic exists in WorkflowCanvas.
 *
 * `serializePipeline()` emits the in-memory (camelCase) `ApiNodeConfig` /
 * `ApiEdgeConfig` shape — it is NOT the snake_case `ApiNodeConfigWire` that
 * the backend returns on `GET /pipelines/{id}`. An HTTP-client adapter maps
 * between the two shapes. These tests assert against the actual camelCase
 * output; the wire-shape assertions live elsewhere.
 */

import { describe, it, expect } from 'vitest';
import { readFileSync } from 'fs';
import { resolve, dirname } from 'path';
import { fileURLToPath } from 'url';
import { serializePipeline, type StoreNode } from '../services/pipelineSerializer';
import type { Edge } from '@xyflow/react';

const __dirname = dirname(fileURLToPath(import.meta.url));

// Test Data

const sampleNodes: StoreNode[] = [
  {
    id: 'n_deploy_001',
    type: 'aiNode',
    position: { x: 100, y: 200 },
    data: {
      type: 'media-ingest',
      label: 'Ingest Media',
      nodeId: 'media-ingest',
      version: 'v1.0.0',
      nodeType: 'media-ingest',
      alias: 'ingest_media',
      category: 'trigger',
      executionPattern: 'lambda',
      configuration: { bucket: 'deploy-bucket' },
      fieldValues: { format: 'mp4', quality: 'high' },
    },
  },
  {
    id: 'n_deploy_002',
    type: 'aiNode',
    position: { x: 400, y: 200 },
    data: {
      type: 'transcode',
      label: 'Transcode Video',
      nodeId: 'transcode-v2',
      version: 'v2.0.0',
      nodeType: 'transcode',
      alias: 'transcode_video',
      category: 'action',
      executionPattern: 'ecs_fargate',
      fieldValues: { codec: 'h265' },
    },
  },
];

const sampleEdges: Edge[] = [
  {
    id: 'e_deploy_001',
    source: 'n_deploy_001',
    target: 'n_deploy_002',
    sourceHandle: 'output',
    targetHandle: 'input',
    data: { dataType: 'video' },
  },
];

// Deploy payload uses serializePipeline() output

describe('Deploy payload uses serializePipeline() output', () => {
  it('serializePipeline() produces the same structure used by deployPipeline', () => {
    const metadata = { name: 'Deploy Test Pipeline', description: 'Testing deploy' };
    const payload = serializePipeline(sampleNodes, sampleEdges, undefined, metadata);

    // The deploy path in usePipelineApi calls:
    //   const payload = serializePipeline(state.nodes, state.edges, settings, metadata);
    //   createPipeline.mutateAsync({ ...payload, deploy: true });
    //
    // Verify the payload has the expected top-level structure
    expect(payload).toHaveProperty('name', 'Deploy Test Pipeline');
    expect(payload).toHaveProperty('description', 'Testing deploy');
    expect(payload).toHaveProperty('configuration');
    expect(payload.configuration).toHaveProperty('nodes');
    expect(payload.configuration).toHaveProperty('edges');
    expect(payload.configuration).toHaveProperty('settings');
  });

  it('serialized nodes use camelCase in-memory ApiNodeConfig shape', () => {
    const payload = serializePipeline(sampleNodes, sampleEdges, undefined, {
      name: 'Deploy Pipeline',
    });

    // serializePipeline() emits the in-memory `ApiNodeConfig` shape
    // (camelCase). The snake_case wire format is produced downstream by
    // the HTTP-client adapter, not by this serializer.
    for (const node of payload.configuration.nodes) {
      expect(node).toHaveProperty('instanceId');
      expect(node).toHaveProperty('nodeType');
      expect(node).toHaveProperty('alias');
      expect(node).toHaveProperty('category');
      expect(node).toHaveProperty('executionPattern');
      expect(node).toHaveProperty('configuration');
      expect(node).toHaveProperty('position');
      expect(node).toHaveProperty('version');

      // Must NOT emit snake_case keys — that is the wire shape,
      // not the serializer output.
      const keys = Object.keys(node);
      expect(keys).not.toContain('instance_id');
      expect(keys).not.toContain('node_type');
      expect(keys).not.toContain('execution_pattern');
      expect(keys).not.toContain('retry_policy');
    }
  });

  it('serialized edges use camelCase in-memory ApiEdgeConfig shape', () => {
    const payload = serializePipeline(sampleNodes, sampleEdges, undefined, {
      name: 'Deploy Pipeline',
    });

    // Same rule as nodes: the serializer emits camelCase.
    for (const edge of payload.configuration.edges) {
      expect(edge).toHaveProperty('id');
      expect(edge).toHaveProperty('source');
      expect(edge).toHaveProperty('target');
      expect(edge).toHaveProperty('sourceHandle');
      expect(edge).toHaveProperty('targetHandle');

      // Must NOT emit snake_case keys.
      const keys = Object.keys(edge);
      expect(keys).not.toContain('source_handle');
      expect(keys).not.toContain('target_handle');
      expect(keys).not.toContain('data_type');
      expect(keys).not.toContain('is_primary');
    }
  });

  it('deploy payload preserves node field values under configuration', () => {
    const payload = serializePipeline(sampleNodes, sampleEdges, undefined, {
      name: 'Deploy Pipeline',
    });

    // serializePipeline merges `data.configuration` + `data.fieldValues`
    // into the single `configuration` field on the in-memory node shape.
    const firstNode = payload.configuration.nodes[0];
    expect(firstNode.configuration).toBeDefined();
    expect(firstNode.configuration).toHaveProperty('bucket', 'deploy-bucket');
    expect(firstNode.configuration).toHaveProperty('format', 'mp4');
    expect(firstNode.configuration).toHaveProperty('quality', 'high');

    const secondNode = payload.configuration.nodes[1];
    expect(secondNode.configuration).toBeDefined();
    expect(secondNode.configuration).toHaveProperty('codec', 'h265');
  });

  it('deploy payload maps node identity fields correctly', () => {
    const payload = serializePipeline(sampleNodes, sampleEdges, undefined, {
      name: 'Deploy Pipeline',
    });

    const first = payload.configuration.nodes[0];
    expect(first.instanceId).toBe('n_deploy_001');
    expect(first.nodeType).toBe('media-ingest');
    expect(first.executionPattern).toBe('lambda');
    expect(first.alias).toBe('ingest_media');
    expect(first.category).toBe('trigger');
    // Position and version are now top-level node fields (no longer merged
    // into the parameters/configuration blob).
    expect(first.position).toEqual({ x: 100, y: 200 });
    expect(first.version).toBe('v1.0.0');

    const second = payload.configuration.nodes[1];
    expect(second.instanceId).toBe('n_deploy_002');
    expect(second.nodeType).toBe('transcode');
    expect(second.executionPattern).toBe('ecs_fargate');
    expect(second.version).toBe('v2.0.0');
  });
});

// Deploy payload includes deploy: true

describe('Deploy payload includes deploy: true', () => {
  it('serializePipeline output can be spread with deploy: true for deploy calls', () => {
    const payload = serializePipeline(sampleNodes, sampleEdges, undefined, {
      name: 'Deploy Pipeline',
    });

    // usePipelineApi.deployPipeline does:
    //   createPipeline.mutateAsync({ ...payload, deploy: true })
    const deployPayload = { ...payload, deploy: true };

    expect(deployPayload.deploy).toBe(true);
    expect(deployPayload.name).toBe('Deploy Pipeline');
    expect(deployPayload.configuration).toBeDefined();
    expect(deployPayload.configuration.nodes).toHaveLength(2);
    expect(deployPayload.configuration.edges).toHaveLength(1);
  });

  it('serializePipeline output can be spread with deploy: false for save calls', () => {
    const payload = serializePipeline(sampleNodes, sampleEdges, undefined, {
      name: 'Save Pipeline',
    });

    // usePipelineApi.savePipeline does:
    //   createPipeline.mutateAsync({ ...payload, deploy: false })
    const savePayload = { ...payload, deploy: false };

    expect(savePayload.deploy).toBe(false);
    expect(savePayload.name).toBe('Save Pipeline');
    expect(savePayload.configuration).toBeDefined();
  });

  it('deploy: true flag does not interfere with serialized configuration', () => {
    const payload = serializePipeline(sampleNodes, sampleEdges, undefined, {
      name: 'Deploy Pipeline',
    });

    const deployPayload = { ...payload, deploy: true };

    // Configuration should be identical whether deploy is true or false
    const savePayload = { ...payload, deploy: false };

    expect(deployPayload.configuration).toEqual(savePayload.configuration);
    expect(deployPayload.name).toBe(savePayload.name);
  });
});

// No ad-hoc serialization in WorkflowCanvas

describe('No ad-hoc serialization in WorkflowCanvas', () => {
  it('WorkflowCanvas source does not contain inline node/edge mapping logic', () => {
    const canvasPath = resolve(__dirname, '../components/WorkflowCanvas.tsx');
    const source = readFileSync(canvasPath, 'utf-8');

    // Ad-hoc serialization patterns that should NOT exist:
    // - storeNodes.map or nodes.map with serialization-like field mapping
    // - storeEdges.map or edges.map with serialization-like field mapping
    // - Direct references to snake_case wire format fields in the component
    expect(source).not.toMatch(/storeNodes\.map/);
    expect(source).not.toMatch(/storeEdges\.map/);

    // Should not contain inline snake_case field assignments (ad-hoc serialization).
    // This is a source-text check on WorkflowCanvas.tsx, not an assertion about
    // `serializePipeline`'s output shape — it guards against the component
    // re-introducing its own wire-shape mapping logic.
    expect(source).not.toMatch(/instance_id\s*:/);
    expect(source).not.toMatch(/node_type\s*:/);
    expect(source).not.toMatch(/execution_pattern\s*:/);
    expect(source).not.toMatch(/source_handle\s*:/);
    expect(source).not.toMatch(/target_handle\s*:/);
  });

  it('WorkflowCanvas delegates deploy to usePipelineApi.deployPipeline', () => {
    const canvasPath = resolve(__dirname, '../components/WorkflowCanvas.tsx');
    const source = readFileSync(canvasPath, 'utf-8');

    // The deploy handler should call pipelineApi.deployPipeline
    expect(source).toMatch(/pipelineApi\.deployPipeline/);

    // Should import usePipelineApi
    expect(source).toMatch(/usePipelineApi/);
  });

  it('usePipelineApi.deployPipeline uses serializePipeline internally', () => {
    const hookPath = resolve(__dirname, '../hooks/usePipelineApi.ts');
    const source = readFileSync(hookPath, 'utf-8');

    // deployPipeline should call serializePipeline
    expect(source).toMatch(/serializePipeline/);

    // deployPipeline should pass deploy: true
    expect(source).toMatch(/deploy:\s*true/);
  });
});
