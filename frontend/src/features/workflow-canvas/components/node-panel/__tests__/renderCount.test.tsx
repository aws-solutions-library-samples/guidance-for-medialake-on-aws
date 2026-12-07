/**
 * N5: typing in one parameter box of a large node does not re-render the other boxes.
 *
 * The fixture has 40 top-level parameters (the spec names mediaconvert-submit, whose
 * 40 count includes group children; a flat 40 measures the same thing). FieldControl is
 * replaced by a counter, so the test counts renders of each box's control.
 */

import { render, screen } from '@/test/utils';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type { NodeVersion } from '../../../api/nodeTypes';
import { useWorkflowStore, type AddNodeSpec } from '../../../store/workflowStore';
import { NodePanel } from '../NodePanel';

const renders = vi.hoisted(() => new Map<string, number>());

vi.mock('../../FieldControl', () => ({
  FieldControl: (props: {
    field: { name: string; label: string };
    value: unknown;
    onChange: (v: unknown) => void;
  }) => {
    renders.set(props.field.name, (renders.get(props.field.name) ?? 0) + 1);
    return (
      <input
        aria-label={props.field.label}
        value={String(props.value ?? '')}
        onChange={(e) => props.onChange(e.target.value)}
      />
    );
  },
}));

const PARAMS = Array.from({ length: 40 }, (_, i) => ({
  name: `p${i}`,
  label: `Param ${i}`,
  type: 'text',
  required: i < 4,
  default: i < 4 ? `d${i}` : undefined,
}));

vi.mock('../../../api/nodeHooks', () => ({
  useNodeVersion: () => ({
    data: {
      nodeId: 'big',
      version: '1.0.0',
      title: 'Big node',
      description: 'Many parameters.',
      configSchema: {},
      connections: { inputs: [], outputs: [] },
      parameters: PARAMS,
    } as unknown as NodeVersion,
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

const spec: AddNodeSpec = {
  nodeId: 'big',
  version: '1.0.0',
  title: 'Big node',
  category: 'utility',
  inputs: [],
  outputs: [],
};

describe('render count (N5)', () => {
  it('typing in one box re-renders only that box', async () => {
    const user = userEvent.setup();
    const a = useWorkflowStore.getState().actions;
    a.resetWorkflow();
    a.addNode(spec, { x: 0, y: 0 });
    const id = useWorkflowStore.getState().nodes[0]!.id;
    render(<NodePanel isOpen onClose={vi.fn()} instanceId={id} />);
    await user.click(screen.getByRole('button', { name: 'Other options' }));

    renders.clear();
    await user.type(screen.getByRole('textbox', { name: 'Param 10' }), 'abc');

    expect(renders.get('p10')).toBeGreaterThanOrEqual(3);
    const others = [...renders.keys()].filter((name) => name !== 'p10');
    expect(others).toEqual([]);
  });
});
