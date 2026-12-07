/**
 * NodePanel end to end against the canvas store: the dialog's name and tabs, Save
 * committing fields and pins in one undo step, a failed Save's summary and focus,
 * the discard confirm on Cancel and Escape, Revert, and the version fetch error.
 *
 * The version fetch, the preset widgets and `confirm()` are stubbed; the store is real.
 */

import { render, screen, waitFor, within } from '@/test/utils';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { NodeVersion } from '../../../api/nodeTypes';
import { useWorkflowStore, type AddNodeSpec } from '../../../store/workflowStore';
import { NodePanel } from '../NodePanel';

const versionQuery = vi.hoisted(() => ({
  current: { data: undefined as unknown, isLoading: false, isError: false, refetch: vi.fn() },
}));
const confirmMock = vi.hoisted(() => vi.fn<(o: unknown) => Promise<boolean>>());

vi.mock('../../../api/nodeHooks', () => ({
  useNodeVersion: () => versionQuery.current,
  useNodeVersions: () => ({ data: [], isLoading: false, isError: false, refetch: vi.fn() }),
}));
vi.mock('@/shared/components/feedback', () => ({ confirm: confirmMock }));
vi.mock('../../presets/PresetPicker', () => ({ PresetPicker: () => null }));
vi.mock('../../presets/PresetProvenanceChip', () => ({ PresetProvenanceChip: () => null }));
vi.mock('../../presets/SaveAsPresetDialog', () => ({ SaveAsPresetDialog: () => null }));
vi.mock('@/shared/components/editor', () => ({
  CodeEditor: () => <textarea />,
  JsonEditor: () => <textarea />,
}));

const VERSION = {
  nodeId: 'send-webhook',
  version: '1.0.0',
  title: 'Send Webhook',
  summary: 'Posts the step input to a URL you choose.',
  description: 'Posts the step input to a URL. Long description.',
  icon: 'Webhook',
  readmeMarkdown: '# Send Webhook\n\nPosts to a URL.',
  connections: {
    inputs: [{ name: 'input', kinds: ['data'] }],
    outputs: [{ name: 'response', kinds: ['data'] }],
  },
  configSchema: {},
  parameters: [
    { name: 'url', type: 'text', label: 'URL', required: true },
    {
      name: 'method',
      type: 'select',
      label: 'Method',
      required: true,
      default: 'POST',
      face: true,
      options: [
        { value: 'POST', label: 'POST' },
        { value: 'PUT', label: 'PUT' },
      ],
    },
    { name: 'timeout', type: 'number', label: 'Timeout', required: false, default: 30 },
  ],
} as unknown as NodeVersion;

const spec: AddNodeSpec = {
  nodeId: 'send-webhook',
  version: '1.0.0',
  title: 'Send Webhook',
  category: 'integration',
  inputs: [{ name: 'input', types: ['data'] }],
  outputs: [{ name: 'response', types: ['data'] }],
};

const store = () => useWorkflowStore.getState();

function placeStep(fieldValues: Record<string, unknown> = { method: 'POST', timeout: 30 }) {
  store().actions.resetWorkflow();
  store().actions.addNode(spec, { x: 0, y: 0 });
  const id = store().nodes[0]!.id;
  store().actions.updateNodeData(id, { label: 'Notify ops', alias: 'notify_ops', fieldValues });
  return id;
}

function open(id: string, onClose = vi.fn()) {
  render(<NodePanel isOpen onClose={onClose} instanceId={id} />);
  return onClose;
}

beforeEach(() => {
  versionQuery.current = { data: VERSION, isLoading: false, isError: false, refetch: vi.fn() };
  confirmMock.mockReset();
});

describe('NodePanel', () => {
  it('is a dialog named by the step name, with Parameters, Settings and Docs tabs', () => {
    open(placeStep());
    const dialog = screen.getByRole('dialog', { name: 'Notify ops' });
    const tabs = within(dialog).getAllByRole('tab');
    expect(tabs.map((tab) => tab.textContent)).toEqual([
      expect.stringContaining('Parameters'),
      expect.stringContaining('Settings'),
      expect.stringContaining('Docs'),
    ]);
    expect(
      within(dialog).getByText('Posts the step input to a URL you choose.')
    ).toBeInTheDocument();
    // The node's own title shows under a renamed step.
    expect(within(dialog).getByText('Send Webhook')).toBeInTheDocument();
  });

  it('names the Parameters tab with its status words', () => {
    open(placeStep());
    expect(screen.getByRole('tab', { name: /Parameters, 1 required not set/ })).toBeInTheDocument();
  });

  it('Save commits fields and pins together, and one Undo reverts both', async () => {
    const user = userEvent.setup();
    const id = placeStep();
    const onClose = open(id);
    await user.type(screen.getByRole('textbox', { name: 'URL' }), 'https://example.com');
    await user.click(screen.getByRole('button', { name: 'Show Method on node' }));
    await user.click(screen.getByRole('button', { name: 'Save' }));

    expect(onClose).toHaveBeenCalled();
    const saved = store().nodes[0]!.data;
    expect(saved.fieldValues.url).toBe('https://example.com');
    expect(saved.faceOverrides).toEqual({ method: false });

    store().actions.undo();
    const undone = store().nodes[0]!.data;
    expect(undone.fieldValues.url).toBeUndefined();
    expect(undone.faceOverrides ?? {}).toEqual({});
  });

  it('a failed Save lists the problems, focuses the field and commits nothing', async () => {
    const user = userEvent.setup();
    const id = placeStep();
    const onClose = open(id);
    await user.click(screen.getByRole('button', { name: 'Save' }));
    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent('1 problem to fix');
    expect(within(alert).getByRole('button', { name: 'Go to URL' })).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole('textbox', { name: 'URL' })).toHaveFocus());
    expect(onClose).not.toHaveBeenCalled();
    expect(store().nodes[0]!.data.fieldValues.url).toBeUndefined();
  });

  it('Cancel with unsaved changes asks first; Keep editing keeps the panel and the draft', async () => {
    const user = userEvent.setup();
    const onClose = open(placeStep());
    await user.type(screen.getByRole('textbox', { name: 'URL' }), 'x');
    confirmMock.mockResolvedValueOnce(false);
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(confirmMock).toHaveBeenCalledWith(
      expect.objectContaining({
        title: 'Discard changes to Notify ops?',
        cancelLabel: 'Keep editing',
      })
    );
    expect(onClose).not.toHaveBeenCalled();
    expect(screen.getByRole('textbox', { name: 'URL' })).toHaveValue('x');

    confirmMock.mockResolvedValueOnce(true);
    await user.keyboard('{Escape}');
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(confirmMock).toHaveBeenCalledTimes(2);
  });

  it('closes without asking when nothing changed', async () => {
    const user = userEvent.setup();
    const onClose = open(placeStep());
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(confirmMock).not.toHaveBeenCalled();
    expect(onClose).toHaveBeenCalled();
  });

  it('Revert N changes returns the draft to how the panel opened', async () => {
    const user = userEvent.setup();
    open(placeStep());
    await user.type(screen.getByRole('textbox', { name: 'URL' }), 'x');
    await user.click(screen.getByRole('button', { name: 'Show Method on node' }));
    await user.click(screen.getByRole('button', { name: 'Revert 2 changes' }));
    expect(screen.getByRole('textbox', { name: 'URL' })).toHaveValue('');
    expect(screen.queryByRole('button', { name: /Revert/ })).not.toBeInTheDocument();
  });

  it('shows the ReadMe under Docs', async () => {
    const user = userEvent.setup();
    open(placeStep());
    await user.click(screen.getByRole('tab', { name: /Docs/ }));
    expect(screen.getByRole('tab', { name: 'ReadMe' })).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByText('Posts to a URL.')).toBeInTheDocument();
  });

  it('shows the version fetch error with Retry and Close', async () => {
    const user = userEvent.setup();
    const refetch = vi.fn();
    versionQuery.current = { data: undefined, isLoading: false, isError: true, refetch };
    const onClose = open(placeStep());
    expect(screen.getByRole('dialog', { name: 'Notify ops' })).toHaveTextContent(
      "Couldn't load this node's settings."
    );
    await user.click(screen.getByRole('button', { name: 'Retry' }));
    expect(refetch).toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: 'Close' }));
    expect(onClose).toHaveBeenCalled();
  });
});
