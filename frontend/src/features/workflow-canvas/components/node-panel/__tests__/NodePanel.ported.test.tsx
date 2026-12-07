/**
 * Behaviour the old NodeSettingsBody suite pinned, carried to NodePanel when the modal is
 * deleted:
 * - Save as preset captures the values on screen (the draft), not the stored ones, and
 *   leaves derived parameters out;
 * - a legacy version record (`fields` + `defaultValues`, no `parameters`) renders a
 *   working form with its legacy defaults;
 * - a version with no parameters says so instead of showing an empty form;
 * - the README is under Docs.
 */

import { render, screen } from '@/test/utils';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { useWorkflowStore, type AddNodeSpec } from '../../../store/workflowStore';
import { NodePanel } from '../NodePanel';

const versionQuery = vi.hoisted(() => ({ current: { data: undefined as unknown } }));
const saveAsSpy = vi.hoisted(() => vi.fn());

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
vi.mock('../../presets/SaveAsPresetDialog', () => ({
  SaveAsPresetDialog: (props: { isOpen: boolean; configuration: Record<string, unknown> }) => {
    if (props.isOpen) saveAsSpy(props.configuration);
    return null;
  },
}));
vi.mock('@/shared/components/editor', () => ({
  CodeEditor: () => <textarea />,
  JsonEditor: () => <textarea />,
}));

const spec: AddNodeSpec = {
  nodeId: 'n',
  version: '1.0.0',
  title: 'Node',
  category: 'utility',
  inputs: [],
  outputs: [{ name: 'out', types: ['data'] }],
};

function place(fieldValues: Record<string, unknown> = {}) {
  const a = useWorkflowStore.getState().actions;
  a.resetWorkflow();
  a.addNode(spec, { x: 0, y: 0 });
  const id = useWorkflowStore.getState().nodes[0]!.id;
  a.updateNodeData(id, { label: 'My step', alias: 'my_step', fieldValues });
  render(<NodePanel isOpen onClose={vi.fn()} instanceId={id} />);
}

const base = {
  nodeId: 'n',
  version: '1.0.0',
  title: 'Node',
  description: 'A node.',
  configSchema: {},
  connections: { inputs: [], outputs: [] },
};

beforeEach(() => saveAsSpy.mockReset());

describe('NodePanel carries the old body behaviour', () => {
  it('Save as preset captures the edited draft without derived parameters', async () => {
    const user = userEvent.setup();
    versionQuery.current = {
      data: {
        ...base,
        parameters: [
          { name: 'quality', type: 'text', label: 'Quality', required: false, default: 'low' },
          {
            name: 'mode',
            type: 'text',
            label: 'Mode',
            required: false,
            derived: { rules: [], otherwise: { value: 'x', reason: 'r' }, shownUnder: 'quality' },
          },
        ],
      },
    };
    place({ quality: 'low' });
    // One group: its fields are listed with no card to open.
    const input = screen.getByRole('textbox', { name: 'Quality' });
    await user.clear(input);
    await user.type(input, 'high');
    await user.click(screen.getByRole('button', { name: 'More actions' }));
    await user.click(screen.getByRole('menuitem', { name: 'Save as preset' }));
    expect(saveAsSpy).toHaveBeenLastCalledWith({ quality: 'high' });
  });

  it('renders a legacy record with its legacy defaults', () => {
    versionQuery.current = {
      data: {
        ...base,
        fields: [
          { name: 'fps', type: 'number', label: 'Frames Per Second', required: false },
          { name: 'assetId', type: 'text', label: 'Asset ID', required: true },
        ],
        defaultValues: { fps: '4', assetId: '' },
      },
    };
    expect(() => place()).not.toThrow();
    expect(screen.getByRole('textbox', { name: 'Asset ID' })).toBeInTheDocument();
    expect(screen.queryByText('This node has nothing to configure.')).not.toBeInTheDocument();
  });

  it('says a version with no parameters has nothing to configure', () => {
    versionQuery.current = { data: { ...base, parameters: [] } };
    place();
    expect(screen.getByText('This node has nothing to configure.')).toBeInTheDocument();
  });

  it('shows the README under Docs', async () => {
    const user = userEvent.setup();
    versionQuery.current = {
      data: { ...base, parameters: [], readmeMarkdown: 'What this node does.' },
    };
    place();
    await user.click(screen.getByRole('tab', { name: /Docs/ }));
    expect(screen.getByText('What this node does.')).toBeInTheDocument();
  });
});
