/**
 * P1.5: the failure-parameter boxes under If it fails (decision 18, AC 18b on a fixture),
 * the read-only facts for settings that cannot be set yet, the inert `label` parameter as
 * a fact, and Reference names fixed at placement.
 */

import { render, screen, waitFor, within } from '@/test/utils';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { NodeVersion } from '../../../api/nodeTypes';
import { useWorkflowStore, type AddNodeSpec } from '../../../store/workflowStore';
import { NodePanel } from '../NodePanel';

const versionQuery = vi.hoisted(() => ({ current: { data: undefined as unknown } }));

vi.mock('../../../api/nodeHooks', () => ({
  useNodeVersion: () => ({
    ...versionQuery.current,
    isLoading: false,
    isError: false,
    refetch: vi.fn(),
  }),
  useNodeVersions: () => ({ data: [], isLoading: false, isError: false, refetch: vi.fn() }),
}));
vi.mock('@/shared/components/feedback', () => ({ confirm: vi.fn() }));
vi.mock('../../presets/PresetPicker', () => ({ PresetPicker: () => null }));
vi.mock('../../presets/PresetProvenanceChip', () => ({ PresetProvenanceChip: () => null }));
vi.mock('../../presets/SaveAsPresetDialog', () => ({ SaveAsPresetDialog: () => null }));

const base = {
  version: '1.0.0',
  executionPattern: 'lambda',
  category: 'ai',
  description: 'A node.',
  configSchema: {},
  maxRetries: 2,
  compute: {
    type: 'lambda',
    default: { profile: 'LIGHT', memoryMb: 1024, timeoutSeconds: 60, ephemeralMb: 512 },
    options: [],
  },
  connections: {
    inputs: [{ name: 'input', kinds: ['data'] }],
    outputs: [{ name: 'out', kinds: ['data'] }],
  },
};

const EMBED = {
  ...base,
  nodeId: 'generate-embeddings',
  title: 'Generate Embeddings',
  parameters: [
    {
      name: 'modality',
      label: 'Modality',
      type: 'select',
      required: true,
      default: 'video',
      options: [
        { value: 'video', label: 'Video' },
        { value: 'text', label: 'Text' },
      ],
    },
    {
      name: 'fail_on_missing',
      label: 'Fail on missing media',
      type: 'boolean',
      required: false,
      default: true,
      appliesWhen: { field: 'modality', in: ['video'] },
      notApplicableReason: 'Text has no media',
      decidesFailure: {
        whenTrue: 'This node also fails when its media is missing.',
        whenFalse: 'Missing media is skipped; the step succeeds.',
      },
    },
  ],
} as unknown as NodeVersion;

const spec = (nodeId: string, title: string): AddNodeSpec => ({
  nodeId,
  version: '1.0.0',
  title,
  category: 'ai',
  inputs: [{ name: 'input', types: ['data'] }],
  outputs: [{ name: 'out', types: ['data'] }],
});

const store = () => useWorkflowStore.getState();

const lastOnClose = { current: vi.fn() };

function open(nodeId: string, title: string, fieldValues: Record<string, unknown> = {}) {
  store().actions.resetWorkflow();
  store().actions.addNode(spec(nodeId, title), { x: 0, y: 0 });
  const id = store().nodes[0]!.id;
  store().actions.updateNodeData(id, { fieldValues });
  lastOnClose.current = vi.fn();
  render(<NodePanel isOpen onClose={lastOnClose.current} instanceId={id} />);
  return id;
}

beforeEach(() => {
  versionQuery.current = { data: EMBED };
});

describe('failure-parameter boxes', () => {
  it('shows one fixed box under If it fails with the sentence for the draft value', async () => {
    const user = userEvent.setup();
    open('generate-embeddings', 'Generate Embeddings', {
      modality: 'video',
      fail_on_missing: true,
    });
    await user.click(screen.getByRole('tab', { name: /Settings/ }));
    await user.click(screen.getByRole('button', { name: /If it fails/ }));
    const box = screen.getByRole('group', { name: 'Fail on missing media' });
    expect(within(box).getByText('Fixed')).toBeInTheDocument();
    expect(
      within(box).getByText('This node also fails when its media is missing.')
    ).toBeInTheDocument();
  });

  it('"Set in Parameters" opens the field and focuses it', async () => {
    const user = userEvent.setup();
    open('generate-embeddings', 'Generate Embeddings', { modality: 'video' });
    await user.click(screen.getByRole('tab', { name: /Settings/ }));
    await user.click(screen.getByRole('button', { name: /If it fails/ }));
    await user.click(
      screen.getByRole('button', { name: 'Set in Parameters: Fail on missing media' })
    );
    await waitFor(() =>
      expect(screen.getByRole('checkbox', { name: 'Fail on missing media' })).toHaveFocus()
    );
  });

  it('follows the draft value, and is absent while the parameter does not apply', async () => {
    const user = userEvent.setup();
    open('generate-embeddings', 'Generate Embeddings', {
      modality: 'video',
      fail_on_missing: false,
    });
    await user.click(screen.getByRole('tab', { name: /Settings/ }));
    await user.click(screen.getByRole('button', { name: /If it fails/ }));
    expect(screen.getByText('Missing media is skipped; the step succeeds.')).toBeInTheDocument();
  });

  it('is absent when the parameter does not apply', async () => {
    const user = userEvent.setup();
    open('generate-embeddings', 'Generate Embeddings', { modality: 'text' });
    await user.click(screen.getByRole('tab', { name: /Settings/ }));
    await user.click(screen.getByRole('button', { name: /If it fails/ }));
    expect(screen.queryByRole('group', { name: 'Fail on missing media' })).not.toBeInTheDocument();
  });
});

describe('step settings', () => {
  it('sets the time limit, retries, waits and a note, saves them on the node, and serializes them', async () => {
    const user = userEvent.setup();
    open('generate-embeddings', 'Generate Embeddings');
    const onClose = lastOnClose.current;
    await user.click(screen.getByRole('tab', { name: /Settings/ }));
    await user.click(screen.getByRole('button', { name: /Time limit and retries/ }));
    await user.click(screen.getByRole('button', { name: /^Note/ }));

    // What each inherits, before anything is set.
    expect(screen.getByText('Node default: 60 seconds')).toBeInTheDocument();
    expect(screen.getByText('Node default: 2')).toBeInTheDocument();

    const timeout = within(screen.getByRole('group', { name: 'Timeout' })).getByRole('textbox');
    await user.clear(timeout);
    await user.type(timeout, '300');
    const retries = within(screen.getByRole('group', { name: 'Retries' })).getByRole('textbox');
    await user.clear(retries);
    await user.type(retries, '5');
    const noteBox = document.querySelector<HTMLElement>('[data-param="step:note"]')!;
    await user.type(within(noteBox).getByRole('textbox'), 'Owned by search.');
    await user.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(onClose).toHaveBeenCalled());

    const data = store().nodes[0]!.data;
    expect(data.retryPolicy).toEqual({ maxAttempts: 5 });
    expect(data.compute).toEqual({ type: 'lambda', timeoutSeconds: 300 });
    expect(data.note).toBe('Owned by search.');

    const { serializePipeline } = await import('../../../services/pipelineSerializer');
    const apiNode = serializePipeline(store().nodes as never, [])!.configuration.nodes[0]!;
    expect(apiNode.retryPolicy).toEqual({ maxAttempts: 5 });
    expect(apiNode.compute).toEqual({ type: 'lambda', timeoutSeconds: 300 });
    expect(apiNode.note).toBe('Owned by search.');
    expect(apiNode.configuration).not.toHaveProperty('label');
  });

  it('refuses a Lambda time limit above 900 s at Save', async () => {
    const user = userEvent.setup();
    open('generate-embeddings', 'Generate Embeddings');
    const onClose = lastOnClose.current;
    await user.click(screen.getByRole('tab', { name: /Settings/ }));
    await user.click(screen.getByRole('button', { name: /Time limit and retries/ }));
    const timeout = within(screen.getByRole('group', { name: 'Timeout' })).getByRole('textbox');
    await user.clear(timeout);
    await user.type(timeout, '1200');
    await user.click(screen.getByRole('button', { name: 'Save' }));
    expect(onClose).not.toHaveBeenCalled();
    expect(screen.getAllByText('Enter 1 to 900 seconds.').length).toBeGreaterThan(0);
  });
});
