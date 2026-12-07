/**
 * AINode stories — one story per node category.
 *
 * Verifies the slim-rail chassis renders correctly for every category,
 * including flow/logic nodes (conditional-branch, wait-for-async-job) and
 * trigger nodes: accent rail, header, type@version subline, port ledger.
 */

import type { Meta, StoryObj } from '@storybook/react';
import { ReactFlow, ReactFlowProvider, Background } from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { AINode } from './AINode';
import type { NodeData, NodeConfig, NodeStatus } from '../types';

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });

const nodeTypes = { aiNode: AINode };

interface NodeSpec {
  name: string;
  category: string;
  label: string;
  nodeId: string;
  icon: string;
  inputs: Array<{ id: string; label: string; type: string; dataTypes: string[] }>;
  outputs: Array<{ id: string; label: string; type: string; dataTypes: string[] }>;
  status?: NodeStatus;
  durationLabel?: string;
}

function buildData(spec: NodeSpec): NodeData {
  const config: NodeConfig = {
    type: spec.nodeId,
    category: spec.category as NodeConfig['category'],
    icon: spec.icon,
    color: '#6366f1',
    label: spec.label,
    description: '',
    inputs: spec.inputs.map((i) => ({ ...i, type: i.type as never })),
    outputs: spec.outputs.map((o) => ({ ...o, type: o.type as never })),
    fields: [],
  };
  return {
    nodeId: spec.nodeId,
    version: '1.2.0',
    type: spec.nodeId,
    label: spec.label,
    config,
    fieldValues: {},
    status: spec.status ?? 'idle',
    replayMeta: spec.durationLabel ? { durationLabel: spec.durationLabel } : undefined,
  };
}

function CanvasStory({ spec }: { spec: NodeSpec }) {
  const nodes = [
    { id: 'story-node', type: 'aiNode', position: { x: 60, y: 60 }, data: buildData(spec) },
  ];
  return (
    <QueryClientProvider client={queryClient}>
      <ReactFlowProvider>
        <div style={{ width: 480, height: 320 }}>
          <ReactFlow nodes={nodes} edges={[]} nodeTypes={nodeTypes} fitView>
            <Background gap={16} size={1} />
          </ReactFlow>
        </div>
      </ReactFlowProvider>
    </QueryClientProvider>
  );
}

const meta: Meta<typeof CanvasStory> = {
  title: 'WorkflowCanvas/AINode',
  component: CanvasStory,
};
export default meta;

type Story = StoryObj<typeof CanvasStory>;

const io = (id: string, label: string, type: string) => ({ id, label, type, dataTypes: [type] });

export const Trigger: Story = {
  args: {
    spec: {
      name: 'Trigger',
      category: 'trigger',
      label: 'S3 Event Trigger',
      nodeId: 'connector-event-trigger',
      icon: 'zap',
      inputs: [],
      outputs: [io('event', 'Event', 'trigger')],
    },
  },
};

export const MediaProcessing: Story = {
  args: {
    spec: {
      name: 'MediaProcessing',
      category: 'media_processing',
      label: 'MediaConvert Submit',
      nodeId: 'mediaconvert-submit',
      icon: 'film',
      inputs: [io('media', 'Media', 'video')],
      outputs: [io('job', 'Job', 'json'), io('failure', 'Failure', 'error')],
    },
  },
};

export const ContentAnalysis: Story = {
  args: {
    spec: {
      name: 'ContentAnalysis',
      category: 'content_analysis',
      label: 'Analyze Text',
      nodeId: 'analyze-text',
      icon: 'brain',
      inputs: [io('text', 'Text', 'text')],
      outputs: [io('analysis', 'Analysis', 'json')],
      status: 'running',
    },
  },
};

export const ContentGeneration: Story = {
  args: {
    spec: {
      name: 'ContentGeneration',
      category: 'content_generation',
      label: 'Image Generation',
      nodeId: 'image-generation',
      icon: 'sparkles',
      inputs: [io('prompt', 'Prompt', 'text')],
      outputs: [io('image', 'Generated Image', 'image'), io('failure', 'Failure', 'error')],
      status: 'success',
      durationLabel: '3.2s',
    },
  },
};

export const DataTransformation: Story = {
  args: {
    spec: {
      name: 'DataTransformation',
      category: 'data_transformation',
      label: 'Extract Metadata',
      nodeId: 'image-metadata-extract',
      icon: 'shuffle',
      inputs: [io('image', 'Image', 'image')],
      outputs: [io('metadata', 'Metadata', 'json')],
    },
  },
};

export const Review: Story = {
  args: {
    spec: {
      name: 'Review',
      category: 'review',
      label: 'Human Review',
      nodeId: 'human-review',
      icon: 'check-circle',
      inputs: [io('item', 'Item', 'any')],
      outputs: [io('approved', 'Approved', 'any'), io('rejected', 'Rejected', 'any')],
    },
  },
};

export const AssetOperations: Story = {
  args: {
    spec: {
      name: 'AssetOperations',
      category: 'asset_operations',
      label: 'Update Asset Metadata',
      nodeId: 'update-asset-metadata',
      icon: 'database',
      inputs: [io('asset', 'Asset', 'data'), io('metadata', 'Metadata', 'json')],
      outputs: [io('asset', 'Asset', 'data')],
    },
  },
};

export const ThirdPartyIntegration: Story = {
  args: {
    spec: {
      name: 'ThirdPartyIntegration',
      category: 'third_party_integration',
      label: 'TMDB Lookup',
      nodeId: 'tmdb-lookup',
      icon: 'plug',
      inputs: [io('title', 'Title', 'text')],
      outputs: [io('result', 'Result', 'json'), io('failure', 'Failure', 'error')],
      status: 'error',
    },
  },
};

export const FlowConditionalBranch: Story = {
  args: {
    spec: {
      name: 'FlowConditionalBranch',
      category: 'flow',
      label: 'Conditional Branch',
      nodeId: 'conditional-branch',
      icon: 'workflow',
      inputs: [io('input', 'Input', 'any')],
      outputs: [
        io('branch_high', 'High Priority', 'any'),
        io('branch_low', 'Low Priority', 'any'),
        io('default', 'Default', 'any'),
      ],
    },
  },
};

export const FlowWaitForAsyncJob: Story = {
  args: {
    spec: {
      name: 'FlowWaitForAsyncJob',
      category: 'flow',
      label: 'Wait For Async Job',
      nodeId: 'wait-for-async-job',
      icon: 'workflow',
      inputs: [io('job', 'Job', 'json')],
      outputs: [io('result', 'Result', 'json'), io('timeout', 'Timeout', 'error')],
    },
  },
};
