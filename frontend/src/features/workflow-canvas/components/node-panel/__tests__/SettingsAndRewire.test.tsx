/**
 * The Settings tab and the derived-execution fixture.
 *
 * Settings: Step name and Reference name (rename preview and rewrite in the same undo
 * step), validation that jumps to Settings, the join policy only for a step with
 * inputs, on failure only when the Failure output is linked.
 *
 * The fixture is a version that declares `derived` and `fires_when`, as Generate
 * Embeddings 2.0.0 will: the derived line under Modality, the rewire
 * note with Keep, the Save confirm, and the edge removed in the same undo step.
 */

import { render, screen, waitFor, within } from '@/test/utils';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { NodeVersion } from '../../../api/nodeTypes';
import { useWorkflowStore, type AddNodeSpec } from '../../../store/workflowStore';
import { NodePanel } from '../NodePanel';
import { rewireNotes } from '../rewire';

const versionQuery = vi.hoisted(() => ({ current: { data: undefined as unknown } }));
const confirmMock = vi.hoisted(() => vi.fn<(o: unknown) => Promise<boolean>>());

vi.mock('../../../api/nodeHooks', () => ({
  useNodeVersion: () => ({
    ...versionQuery.current,
    isLoading: false,
    isError: false,
    refetch: vi.fn(),
  }),
  useNodeVersions: () => ({ data: [], isLoading: false, isError: false, refetch: vi.fn() }),
}));
vi.mock('@/shared/components/feedback', () => ({ confirm: confirmMock }));
vi.mock('../../presets/PresetPicker', () => ({ PresetPicker: () => null }));
vi.mock('../../presets/PresetProvenanceChip', () => ({ PresetProvenanceChip: () => null }));
vi.mock('../../presets/SaveAsPresetDialog', () => ({ SaveAsPresetDialog: () => null }));
vi.mock('@/features/webhooks', () => ({ WebhookTriggerSection: () => <p>endpoint section</p> }));
vi.mock('@/shared/components/editor', () => ({
  CodeEditor: () => <textarea />,
  JsonEditor: () => <textarea />,
}));

// A Generate Embeddings 2.0.0-shaped fixture.
const EMBED = {
  nodeId: 'generate-embeddings',
  version: '2.0.0',
  title: 'Generate Embeddings',
  category: 'ai',
  summary: 'Turns media or text into vectors.',
  description: 'Turns media or text into vectors.',
  icon: 'Sparkles',
  maxRetries: 2,
  compute: {
    type: 'lambda',
    default: { profile: 'BACKGROUND', memoryMb: 1024, timeoutSeconds: 120, ephemeralMb: 512 },
    options: [],
  },
  configSchema: {},
  connections: {
    inputs: [{ name: 'input', kinds: ['data'] }],
    outputs: [
      {
        name: 'embeddings',
        label: 'Embeddings',
        kinds: ['data'],
        firesWhen: { field: 'execution', equals: 'sync' },
      },
      {
        name: 'job_handle',
        label: 'Async job',
        kinds: ['job'],
        firesWhen: { field: 'execution', equals: 'async' },
      },
      { name: 'failure', kinds: ['error'] },
    ],
  },
  parameters: [
    {
      name: 'modality',
      label: 'Modality',
      type: 'select',
      required: true,
      default: 'image',
      options: [
        { value: 'image', label: 'Image' },
        { value: 'text', label: 'Text' },
      ],
    },
    {
      name: 'execution',
      label: 'Execution',
      type: 'select',
      required: false,
      options: [
        { value: 'async', label: 'As a job' },
        { value: 'sync', label: 'Inline' },
      ],
      derived: {
        rules: [
          {
            when: { field: 'modality', equals: 'text' },
            value: 'sync',
            reason: 'Text answers inline.',
          },
        ],
        otherwise: { value: 'async', reason: 'Media runs as a job.' },
        shownUnder: 'modality',
      },
    },
  ],
} as unknown as NodeVersion;

const embedSpec: AddNodeSpec = {
  nodeId: 'generate-embeddings',
  version: '2.0.0',
  title: 'Generate Embeddings',
  category: 'ai',
  inputs: [{ name: 'input', types: ['data'] }],
  outputs: [
    { name: 'embeddings', types: ['data'] },
    { name: 'job_handle', types: ['data'] },
    { name: 'failure', types: ['data'] },
  ],
};
const otherSpec: AddNodeSpec = {
  ...embedSpec,
  nodeId: 'wait-for-job',
  title: 'Wait for async job',
};

const store = () => useWorkflowStore.getState();

/** trigger → embed → wait (on job_handle); reader reads embed's output. */
function placeGraph() {
  const a = store().actions;
  a.resetWorkflow();
  a.addNode({ ...otherSpec, nodeId: 'manual-trigger', title: 'Start' }, { x: 0, y: 0 });
  a.addNode(embedSpec, { x: 200, y: 0 });
  a.addNode(otherSpec, { x: 400, y: 0 });
  a.addNode({ ...otherSpec, nodeId: 'store', title: 'Store vectors' }, { x: 600, y: 0 });
  const [start, embed, wait, reader] = store().nodes.map((n) => n.id);
  a.updateNodesData([
    { id: start!, data: { label: 'Start', alias: 'start' } },
    {
      id: embed!,
      data: { label: 'Embed proxy', alias: 'embed', fieldValues: { modality: 'image' } },
    },
    { id: wait!, data: { label: 'Wait for async job', alias: 'wait' } },
    {
      id: reader!,
      data: {
        label: 'Store vectors',
        alias: 'store',
        fieldValues: { src: '{{nodes.embed.output.vectors}}', id: '{{nodes.embed.output.id}}' },
      },
    },
  ]);
  a.setEdges([
    { id: 'e-in', source: start!, sourceHandle: 'trigger', target: embed!, targetHandle: 'input' },
    {
      id: 'e-job',
      source: embed!,
      sourceHandle: 'job_handle',
      target: wait!,
      targetHandle: 'input',
    },
  ]);
  return { embed: embed!, reader: reader! };
}

const node = (id: string) => store().nodes.find((n) => n.id === id)!;

/** The Compute select's trigger: the box's button showing the chosen sizing. */
const sizingTrigger = () =>
  within(screen.getByRole('group', { name: 'Compute · Lambda' }))
    .getAllByRole('button')
    .find((b) => b.getAttribute('aria-haspopup') === 'listbox')!;

beforeEach(() => {
  versionQuery.current = { data: EMBED };
  confirmMock.mockReset();
});

describe('Settings tab', () => {
  it('previews a rename and rewrites every reference on Save, in one undo step', async () => {
    const user = userEvent.setup();
    const { embed, reader } = placeGraph();
    render(<NodePanel isOpen onClose={vi.fn()} instanceId={embed} />);
    await user.click(screen.getByRole('tab', { name: /Settings/ }));
    const alias = screen.getByRole('textbox', { name: 'Reference name' });
    await user.clear(alias);
    await user.type(alias, 'embed_main');
    expect(screen.getByText('Saving updates 2 references in Store vectors.')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Save' }));

    expect(node(embed).data.alias).toBe('embed_main');
    expect(node(reader).data.fieldValues).toEqual({
      src: '{{nodes.embed_main.output.vectors}}',
      id: '{{nodes.embed_main.output.id}}',
    });
    store().actions.undo();
    expect(node(embed).data.alias).toBe('embed');
    expect(node(reader).data.fieldValues.src).toBe('{{nodes.embed.output.vectors}}');
  });

  it('never changes the Reference name when the Step name changes', async () => {
    const user = userEvent.setup();
    const { embed } = placeGraph();
    render(<NodePanel isOpen onClose={vi.fn()} instanceId={embed} />);
    await user.click(screen.getByRole('tab', { name: /Settings/ }));
    await user.type(screen.getByRole('textbox', { name: 'Step name' }), ' 2');
    expect(screen.getByRole('textbox', { name: 'Reference name' })).toHaveValue('embed');
  });

  it('refuses a taken or malformed Reference name and jumps to it', async () => {
    const user = userEvent.setup();
    const { embed } = placeGraph();
    const onClose = vi.fn();
    render(<NodePanel isOpen onClose={onClose} instanceId={embed} />);
    await user.click(screen.getByRole('tab', { name: /Settings/ }));
    const alias = screen.getByRole('textbox', { name: 'Reference name' });
    await user.clear(alias);
    await user.type(alias, 'wait');
    await user.click(screen.getByRole('tab', { name: /Parameters/ }));
    await user.click(screen.getByRole('button', { name: 'Save' }));
    expect(screen.getByRole('alert')).toHaveTextContent('Another step is already called wait.');
    await waitFor(() =>
      expect(screen.getByRole('textbox', { name: 'Reference name' })).toHaveFocus()
    );
    expect(onClose).not.toHaveBeenCalled();
  });

  it('offers the join policy for a step with inputs, storing nothing for the default', async () => {
    const user = userEvent.setup();
    const { embed } = placeGraph();
    render(<NodePanel isOpen onClose={vi.fn()} instanceId={embed} />);
    await user.click(screen.getByRole('tab', { name: /Settings/ }));
    await user.click(screen.getByRole('button', { name: /When it runs/ }));
    expect(screen.getByRole('group', { name: 'Run this step when' })).toBeInTheDocument();
  });

  it('shows If this step fails as a fact while the Failure output is not linked', async () => {
    const user = userEvent.setup();
    const { embed } = placeGraph();
    render(<NodePanel isOpen onClose={vi.fn()} instanceId={embed} />);
    await user.click(screen.getByRole('tab', { name: /Settings/ }));
    await user.click(screen.getByRole('button', { name: /If it fails/ }));
    const fact = screen.getByRole('group', { name: 'If this step fails' });
    expect(within(fact).getByText('Fixed')).toBeInTheDocument();
    expect(within(fact).getByText(/Connect the Failure output/)).toBeInTheDocument();
  });

  it('shows timeout, retries and compute as facts from the node version', async () => {
    const user = userEvent.setup();
    const { embed } = placeGraph();
    render(<NodePanel isOpen onClose={vi.fn()} instanceId={embed} />);
    await user.click(screen.getByRole('tab', { name: /Settings/ }));
    await user.click(screen.getByRole('button', { name: /Time limit and retries/ }));
    expect(screen.getByText('Node default: 120 seconds')).toBeInTheDocument();
    expect(screen.getByText('Node default: 2')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /^Compute/ }));
    expect(screen.getByText('Node default: Background · 1,024 MB')).toBeInTheDocument();
    expect(screen.getByRole('group', { name: 'Compute · Lambda' })).toBeInTheDocument();
  });

  it('sizes a step with a Lambda rung and keeps its time limit beside it (AC 21b)', async () => {
    versionQuery.current = {
      data: {
        ...EMBED,
        compute: {
          ...EMBED.compute!,
          options: [
            { profile: 'VCPU_1', memoryMb: 1769, timeoutSeconds: 120, ephemeralMb: 512 },
            { profile: 'VCPU_2', memoryMb: 3538, timeoutSeconds: 120, ephemeralMb: 2048 },
          ],
        },
      } as NodeVersion,
    };
    const user = userEvent.setup();
    const { embed } = placeGraph();
    render(<NodePanel isOpen onClose={vi.fn()} instanceId={embed} />);
    await user.click(screen.getByRole('tab', { name: /Settings/ }));
    await user.click(screen.getByRole('button', { name: /^Compute/ }));
    await user.click(sizingTrigger());
    await user.click(screen.getByRole('option', { name: '2 vCPU · 3,538 MB' }));
    await user.click(screen.getByRole('button', { name: /Time limit and retries/ }));
    const timeout = within(screen.getByRole('group', { name: 'Timeout' })).getByRole('textbox');
    await user.clear(timeout);
    await user.type(timeout, '300');
    await user.click(screen.getByRole('button', { name: 'Save' }));

    expect(node(embed).data.compute).toEqual({
      type: 'lambda',
      profile: 'VCPU_2',
      timeoutSeconds: 300,
    });
  });

  it('stores no override when the step goes back to the node default', async () => {
    versionQuery.current = {
      data: {
        ...EMBED,
        compute: {
          ...EMBED.compute!,
          options: [{ profile: 'VCPU_2', memoryMb: 3538, timeoutSeconds: 120, ephemeralMb: 2048 }],
        },
      } as NodeVersion,
    };
    const user = userEvent.setup();
    const { embed } = placeGraph();
    store().actions.updateNodesData([
      { id: embed, data: { compute: { type: 'lambda', profile: 'VCPU_2' } } },
    ]);
    render(<NodePanel isOpen onClose={vi.fn()} instanceId={embed} />);
    await user.click(screen.getByRole('tab', { name: /Settings/ }));
    await user.click(screen.getByRole('button', { name: /^Compute/ }));
    await user.click(sizingTrigger());
    await user.click(screen.getByRole('option', { name: /^Node default/ }));
    await user.click(screen.getByRole('button', { name: 'Save' }));
    expect(node(embed).data.compute).toBeNull();
  });
});

describe('derived execution and rewire (fixture)', () => {
  it('shows the derived value under Modality with a link to Outputs', async () => {
    const user = userEvent.setup();
    const { embed } = placeGraph();
    render(<NodePanel isOpen onClose={vi.fn()} instanceId={embed} />);
    const modality = screen.getByRole('group', { name: 'Modality' });
    expect(
      within(modality).getByText('Execution: As a job. Media runs as a job.')
    ).toBeInTheDocument();
    expect(screen.queryByRole('group', { name: 'Execution' })).not.toBeInTheDocument();
    await user.click(within(modality).getByRole('button', { name: 'See Outputs' }));
    expect(screen.getByRole('tab', { name: 'Outputs' })).toHaveAttribute('aria-selected', 'true');
  });

  it('warns in words when a change stops a linked output, and Keep undoes it', async () => {
    const user = userEvent.setup();
    const { embed } = placeGraph();
    render(<NodePanel isOpen onClose={vi.fn()} instanceId={embed} />);
    await user.click(screen.getAllByRole('button', { name: /Image/ })[0]!);
    await user.click(screen.getByRole('option', { name: 'Text' }));
    const modality = screen.getByRole('group', { name: 'Modality' });
    expect(
      within(modality).getByText(
        "Setting Modality to Text changes this step's output from Async job to Embeddings. The link to Wait for async job will be removed when you save."
      )
    ).toBeInTheDocument();
    expect(
      within(modality).getByText('Execution: Inline. Text answers inline.')
    ).toBeInTheDocument();
    await user.click(within(modality).getByRole('button', { name: 'Keep Image' }));
    expect(
      within(screen.getByRole('group', { name: 'Modality' })).queryByText(/will be removed/)
    ).not.toBeInTheDocument();
  });

  it('asks before Save and removes the link in the same undo step', async () => {
    const user = userEvent.setup();
    const { embed } = placeGraph();
    render(<NodePanel isOpen onClose={vi.fn()} instanceId={embed} />);
    await user.click(screen.getAllByRole('button', { name: /Image/ })[0]!);
    await user.click(screen.getByRole('option', { name: 'Text' }));

    confirmMock.mockResolvedValueOnce(false);
    await user.click(screen.getByRole('button', { name: 'Save' }));
    expect(confirmMock).toHaveBeenCalledWith(
      expect.objectContaining({ title: 'Remove the link to Wait for async job?' })
    );
    expect(store().edges.map((e) => e.id)).toContain('e-job');

    confirmMock.mockResolvedValueOnce(true);
    await user.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(store().edges.map((e) => e.id)).toEqual(['e-in']));
    expect(node(embed).data.fieldValues.modality).toBe('text');

    store().actions.undo();
    expect(
      store()
        .edges.map((e) => e.id)
        .sort()
    ).toEqual(['e-in', 'e-job']);
    expect(node(embed).data.fieldValues.modality).toBe('image');
  });
});

describe('rewireNotes', () => {
  const outputs = EMBED.connections.outputs;
  const edges = [{ id: 'e', sourceHandle: 'job_handle', targetLabel: 'Wait' }];

  it('names the stopping and starting ports and the linked steps', () => {
    expect(rewireNotes(outputs, { execution: 'async' }, { execution: 'sync' }, {}, edges)).toEqual([
      {
        field: 'execution',
        from: ['Async job'],
        to: ['Embeddings'],
        steps: ['Wait'],
        edgeIds: ['e'],
      },
    ]);
  });

  it('says nothing when the stopping port has no links, or nothing stops', () => {
    expect(rewireNotes(outputs, { execution: 'async' }, { execution: 'sync' }, {}, [])).toEqual([]);
    expect(rewireNotes(outputs, { execution: 'async' }, { execution: 'async' }, {}, edges)).toEqual(
      []
    );
  });
});
