/**
 * Updating a node type: the plan for every step of the type (undeclared parameters and
 * pins removed, derived values recomputed, lost links listed, one range per type), the
 * badge's confirm and one undo step, the Change Log staging it in the draft for Save, and
 * the serializer sending `versionRange`.
 */

import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { NodeVersion } from '../../../api/nodeTypes';
import { serializePipeline, deserializePipeline } from '../../../services/pipelineSerializer';
import { useWorkflowStore, type AddNodeSpec } from '../../../store/workflowStore';
import { NodeUpdateBadge } from '../../NodeUpdateBadge';
import { NodePanel } from '../NodePanel';
import { planVersionUpdate } from '../versionUpdate';

const confirmMock = vi.hoisted(() =>
  vi.fn<(o: { title: string; message: ReactNode }) => Promise<boolean>>()
);
const apiGet = vi.hoisted(() => vi.fn());
const panelQuery = vi.hoisted(() => ({ current: { data: undefined as unknown } }));

vi.mock('@/shared/components/feedback', () => ({ confirm: confirmMock }));
vi.mock('@/shared/api', async (orig) => ({ ...(await orig<object>()), api: { get: apiGet } }));
vi.mock('../../../api/nodeHooks', async (orig) => {
  const real = await orig<typeof import('../../../api/nodeHooks')>();
  return {
    ...real,
    useNodeVersion: () => ({
      ...panelQuery.current,
      isLoading: false,
      isError: false,
      refetch: vi.fn(),
    }),
    useNodeVersions: () => ({
      data: [
        {
          nodeId: 'embed',
          version: '2.0.0',
          createdAt: '',
          changeKind: 'breaking',
          breaking: true,
        },
        { nodeId: 'embed', version: '1.2.0', createdAt: '' },
      ],
      isLoading: false,
      isError: false,
      refetch: vi.fn(),
    }),
    nodeVersionQueryOptions: (nodeId: string, version: string) => ({
      queryKey: ['node-version', nodeId, version],
      queryFn: () => apiGet(nodeId, version),
    }),
  };
});
vi.mock('../../presets/PresetPicker', () => ({ PresetPicker: () => null }));
vi.mock('../../presets/PresetProvenanceChip', () => ({ PresetProvenanceChip: () => null }));
vi.mock('../../presets/SaveAsPresetDialog', () => ({ SaveAsPresetDialog: () => null }));

const V1 = {
  nodeId: 'embed',
  version: '1.2.0',
  title: 'Generate Embeddings',
  category: 'ai',
  description: 'Vectors.',
  configSchema: {},
  connections: {
    inputs: [{ name: 'input', kinds: ['data'] }],
    outputs: [
      { name: 'embeddings', kinds: ['data'] },
      { name: 'job_handle', kinds: ['job'] },
    ],
  },
  parameters: [
    {
      name: 'modality',
      label: 'Modality',
      type: 'select',
      required: true,
      default: 'image',
      options: [],
    },
    {
      name: 'execution',
      label: 'Execution',
      type: 'select',
      required: false,
      default: 'async',
      options: [],
    },
  ],
} as unknown as NodeVersion;

const V2 = {
  ...V1,
  version: '2.0.0',
  connections: {
    inputs: [{ name: 'input', kinds: ['data'] }],
    outputs: [
      { name: 'embeddings', kinds: ['data'], firesWhen: { field: 'execution', equals: 'sync' } },
      { name: 'job_handle', kinds: ['job'], firesWhen: { field: 'execution', equals: 'async' } },
    ],
  },
  parameters: [
    V1.parameters![0],
    {
      name: 'execution',
      label: 'Execution',
      type: 'select',
      required: false,
      options: [],
      derived: {
        rules: [
          {
            when: { field: 'modality', equals: 'text' },
            value: 'sync',
            reason: 'Text answers inline',
          },
        ],
        otherwise: { value: 'async', reason: 'Runs as a job' },
        shownUnder: 'modality',
      },
    },
  ],
} as unknown as NodeVersion;

const spec = (nodeId: string, title: string): AddNodeSpec => ({
  nodeId,
  version: '1.2.0',
  title,
  category: 'ai',
  inputs: [{ name: 'input', types: ['data'] }],
  outputs: [
    { name: 'embeddings', types: ['data'] },
    { name: 'job_handle', types: ['data'] },
  ],
});

const store = () => useWorkflowStore.getState();

/** Two embed steps (text and image) and a waiter on each one's job output. */
function placeGraph() {
  const a = store().actions;
  a.resetWorkflow();
  a.addNode(spec('embed', 'Embed text'), { x: 0, y: 0 });
  a.addNode(spec('embed', 'Embed image'), { x: 0, y: 0 });
  a.addNode(spec('wait', 'Wait'), { x: 0, y: 0 });
  const [text, image, wait] = store().nodes.map((n) => n.id) as [string, string, string];
  a.updateNodesData([
    {
      id: text,
      data: {
        label: 'Embed text',
        fieldValues: { modality: 'text', execution: 'async', legacy: 1 },
        faceOverrides: { legacy: true, modality: true },
      },
    },
    {
      id: image,
      data: { label: 'Embed image', fieldValues: { modality: 'image', execution: 'async' } },
    },
  ]);
  a.setEdges([
    { id: 'e-text', source: text, sourceHandle: 'job_handle', target: wait, targetHandle: 'input' },
    {
      id: 'e-image',
      source: image,
      sourceHandle: 'job_handle',
      target: wait,
      targetHandle: 'input',
    },
  ]);
  return { text, image, wait };
}

const node = (id: string) => store().nodes.find((n) => n.id === id)!;
const wrap = (ui: ReactNode) =>
  render(<QueryClientProvider client={new QueryClient()}>{ui}</QueryClientProvider>);

beforeEach(() => {
  confirmMock.mockReset();
  apiGet.mockReset();
  apiGet.mockResolvedValue(V2);
  panelQuery.current = { data: V1 };
});

describe('planVersionUpdate', () => {
  it('plans every step of the type and lists the links that would be lost', () => {
    const { text, image } = placeGraph();
    const plan = planVersionUpdate(V2, { nodes: store().nodes as never, edges: store().edges });
    expect(plan.steps).toBe(2);
    expect(plan.breaking).toBe(true);
    const byId = new Map(plan.commit.versionUpdates.map((u) => [u.id, u]));
    expect(byId.get(text)).toMatchObject({
      version: '2.0.0',
      removeParams: ['legacy'],
      setParams: { execution: 'sync' },
      versionRange: '~2.0.0',
    });
    expect(byId.get(image)).toMatchObject({ removeParams: [], versionRange: '~2.0.0' });
    expect(byId.get(image)?.setParams).toBeUndefined();
    // Text now answers inline, so its job output stops; the image step keeps its link.
    expect(plan.dropped).toEqual([{ edgeId: 'e-text', from: 'Embed text', to: 'Wait' }]);
  });
});

describe('NodeUpdateBadge', () => {
  const update = {
    state: 'update_available' as const,
    currentVersion: '1.2.0',
    latestVersion: '2.0.0',
    hasBreakingChanges: true,
  };

  it('confirms once with the count, the breaking notice and the lost link; one undo reverts it', async () => {
    const user = userEvent.setup();
    const { text, image } = placeGraph();
    confirmMock.mockResolvedValue(true);
    wrap(<NodeUpdateBadge instanceId={image} update={update} />);
    await user.click(screen.getByRole('button'));
    await waitFor(() => expect(node(text).data.version).toBe('2.0.0'));

    expect(confirmMock).toHaveBeenCalledTimes(1);
    const { title, message } = confirmMock.mock.calls[0]![0];
    expect(title).toBe('Update Generate Embeddings to 2.0.0?');
    render(<>{message}</>);
    expect(screen.getByText('Updates 2 steps that use Generate Embeddings.')).toBeInTheDocument();
    expect(screen.getByText(/2.0.0 is a breaking update/)).toBeInTheDocument();
    expect(screen.getByText('Removes the link from Embed text to Wait')).toBeInTheDocument();
    expect(screen.getByText('Clears settings 2.0.0 no longer has: legacy')).toBeInTheDocument();

    expect(node(image).data.version).toBe('2.0.0');
    expect(node(text).data.fieldValues).toEqual({ modality: 'text', execution: 'sync' });
    expect(node(text).data.configuration).toEqual({ modality: 'text', execution: 'sync' });
    expect(node(text).data.faceOverrides).toEqual({ modality: true });
    expect(store().edges.map((e) => e.id)).toEqual(['e-image']);

    store().actions.undo();
    expect(node(text).data.version).toBe('1.2.0');
    expect(node(image).data.version).toBe('1.2.0');
    expect(
      store()
        .edges.map((e) => e.id)
        .sort()
    ).toEqual(['e-image', 'e-text']);
  });

  it('stages nothing when the confirm is declined', async () => {
    const user = userEvent.setup();
    const { image } = placeGraph();
    confirmMock.mockResolvedValue(false);
    wrap(<NodeUpdateBadge instanceId={image} update={update} />);
    await user.click(screen.getByRole('button'));
    await waitFor(() => expect(confirmMock).toHaveBeenCalled());
    expect(store().nodes.every((n) => n.data.version === '1.2.0')).toBe(true);
    expect(store().edges).toHaveLength(2);
  });

  it('stages nothing when the target version cannot be fetched', async () => {
    const user = userEvent.setup();
    const { image } = placeGraph();
    apiGet.mockRejectedValue(new Error('404'));
    wrap(<NodeUpdateBadge instanceId={image} update={update} />);
    await user.click(screen.getByRole('button'));
    await waitFor(() => expect(apiGet).toHaveBeenCalled());
    expect(confirmMock).not.toHaveBeenCalled();
    expect(store().nodes.every((n) => n.data.version === '1.2.0')).toBe(true);
  });
});

describe('Change Log update', () => {
  it('stages the update in the draft and applies it to every step on Save', async () => {
    const user = userEvent.setup();
    const { text, image } = placeGraph();
    confirmMock.mockResolvedValue(true);
    wrap(<NodePanel isOpen onClose={vi.fn()} instanceId={image} />);
    await user.click(screen.getByRole('tab', { name: /Docs/ }));
    await user.click(screen.getByRole('tab', { name: /Change Log/ }));
    await user.click(screen.getByRole('button', { name: 'Update to 2.0.0' }));
    await waitFor(() => expect(screen.getByText(/Staged: 2.0.0/)).toBeInTheDocument());
    // Nothing is on the canvas until Save.
    expect(node(text).data.version).toBe('1.2.0');
    expect(within(screen.getByRole('dialog')).getByLabelText('Version 2.0.0')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(node(text).data.version).toBe('2.0.0'));
    expect(node(image).data.version).toBe('2.0.0');
    // The lost link was confirmed with the update, so Save does not ask again.
    expect(confirmMock).toHaveBeenCalledTimes(1);
    expect(store().edges.map((e) => e.id)).toEqual(['e-image']);
  });
});

describe('serializer', () => {
  it('sends versionRange for an updated step and reads it back', () => {
    const { image } = placeGraph();
    store().actions.applyPanelCommit(
      planVersionUpdate(V2, { nodes: store().nodes as never, edges: store().edges }).commit
    );
    const payload = serializePipeline(store().nodes as never, store().edges as never);
    const sent = payload.configuration.nodes.find((n) => n.instanceId === image)!;
    expect(sent).toMatchObject({ version: '2.0.0', versionRange: '~2.0.0' });
    const waitNode = payload.configuration.nodes.find((n) => n.nodeType === 'wait')!;
    expect(waitNode).not.toHaveProperty('versionRange');
    const { nodes } = deserializePipeline(payload.configuration as never);
    expect(nodes.find((n) => n.id === image)!.data.versionRange).toBe('~2.0.0');
  });
});
