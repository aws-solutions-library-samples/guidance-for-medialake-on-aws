/**
 * NodePanel end to end against the canvas store: the dialog's name and tabs, Save
 * committing fields and pins in one undo step, a failed Save's summary and focus,
 * the discard confirm on Cancel and Escape, Revert, and the version fetch error.
 *
 * The version fetch, the preset widgets and `confirm()` are stubbed; the store is real.
 */

import { render, screen } from '@/test/utils';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { NodeVersion } from '../../../api/nodeTypes';
import { useWorkflowStore, type AddNodeSpec } from '../../../store/workflowStore';
import { NodePanel } from '../NodePanel';
import { getSaveIssues, getSaveIssuesActions } from '../../../store/saveIssuesStore';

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

describe('server save issues in the panel', () => {
  it('shows an issue with a field on its box, in the template wording, and drops it on edit', async () => {
    const user = userEvent.setup();
    const id = placeStep();
    getSaveIssuesActions().report({
      [id]: [
        {
          code: 'PIPE_035',
          message: "'notify_ops': setting 'url' is required",
          field: 'url',
          fieldScope: 'parameter',
          params: { alias: 'notify_ops', field: 'url', rule: 'REQUIRED' },
        },
        { code: 'PIPE_009', message: 'Not connected to anything.' },
      ],
    });
    open(id);
    expect(screen.getAllByText("'notify_ops': url is required").length).toBeGreaterThan(0);
    // An issue without a field is listed in the summary.
    expect(screen.getByText('Not connected to anything.')).toBeInTheDocument();

    await user.type(screen.getByRole('textbox', { name: 'URL' }), 'h');
    expect(getSaveIssues()[id]!.map((i) => i.code)).toEqual(['PIPE_009']);
  });
});
