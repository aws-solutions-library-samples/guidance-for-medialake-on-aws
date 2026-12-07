/**
 * Nested groups, locked selects, and label association in the node settings form.
 *
 * All three were QA findings: groups rendered an "unsupported field type" chip
 * (so map-items' whole configuration was unreachable or raw JSON), a
 * single-option select read as a broken dropdown, and every control announced
 * as an unnamed textbox because the visible label was an unassociated sibling.
 */

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { ParameterFormHarness as NodeForm } from '../components/node-panel/__tests__/parameterFormHarness';
import { useWorkflowStore } from '../store';
import type { NodeFieldDescriptor } from '../api/nodeTypes';

const groupField = (): NodeFieldDescriptor =>
  ({
    name: 'chunking',
    type: 'group',
    label: 'Chunking',
    required: true,
    description: 'How items are split',
    children: [
      {
        name: 'strategy',
        type: 'select',
        label: 'Strategy',
        required: true,
        options: [
          { value: 'size', label: 'Fixed items per chunk' },
          { value: 'count', label: 'Fixed number of chunks' },
        ],
      },
      {
        name: 'chunk_size',
        type: 'number',
        label: 'Items Per Chunk',
        visibleWhen: { field: 'strategy', equals: 'size' },
      },
      {
        name: 'chunk_count',
        type: 'number',
        label: 'Number Of Chunks',
        visibleWhen: { field: 'strategy', equals: 'count' },
      },
    ],
  }) as unknown as NodeFieldDescriptor;

function renderForm(fields: NodeFieldDescriptor[], defaults: Record<string, unknown> = {}) {
  const onSubmit = vi.fn();
  render(<NodeForm fields={fields} defaultValues={defaults} onSubmit={onSubmit} />);
  return { onSubmit };
}

describe('ParameterForm nested groups', () => {
  it('renders group children as real inputs instead of an unsupported chip', async () => {
    renderForm([groupField()], { chunking: { strategy: 'size', chunk_size: 5 } });

    expect(screen.getAllByRole('group', { name: /chunking/i }).length).toBeGreaterThan(0);
    expect(screen.getByRole('spinbutton', { name: /items per chunk/i })).toHaveValue(5);
    expect(screen.queryByText(/unsupported field type/i)).not.toBeInTheDocument();
  });

  it('submits the nested shape the backend expects', async () => {
    const user = userEvent.setup();
    const { onSubmit } = renderForm([groupField()], {
      chunking: { strategy: 'size', chunk_size: 5 },
    });

    await user.clear(screen.getByRole('spinbutton', { name: /items per chunk/i }));
    await user.type(screen.getByRole('spinbutton', { name: /items per chunk/i }), '25');
    await user.click(screen.getByRole('button', { name: /submit/i }));

    await waitFor(() => expect(onSubmit).toHaveBeenCalled());
    // Nested, NOT flattened to "chunking.chunk_size".
    expect(onSubmit.mock.calls[0]![0]).toMatchObject({
      chunking: { strategy: 'size', chunk_size: 25 },
    });
  });

  it('applies a child visibility rule against the group, not the whole form', async () => {
    renderForm([groupField()], { chunking: { strategy: 'count', chunk_count: 4 } });

    expect(screen.getByRole('spinbutton', { name: /number of chunks/i })).toBeInTheDocument();
    expect(screen.queryByRole('spinbutton', { name: /items per chunk/i })).not.toBeInTheDocument();
  });
});

describe('ParameterForm locked selects', () => {
  it('renders a single-option select as a static value, not a dropdown', () => {
    const field = {
      name: 'execution_mode',
      type: 'select',
      label: 'Execution Mode',
      options: [{ value: 'inline', label: 'Inline' }],
      description: 'Distributed Map is a later phase',
    } as unknown as NodeFieldDescriptor;

    renderForm([field], { execution_mode: 'inline' });

    expect(screen.getByText('Inline')).toBeInTheDocument();
    expect(screen.getByText(/only option/i)).toBeInTheDocument();
    // A dropdown here would invite "where are the other modes?".
    expect(
      screen.queryByRole('button', { name: /execution mode/i, expanded: false })
    ).not.toBeInTheDocument();
  });

  it('still renders a real select when there is a genuine choice', () => {
    const field = {
      name: 'mode',
      type: 'select',
      label: 'Mode',
      options: [
        { value: 'a', label: 'Alpha' },
        { value: 'b', label: 'Beta' },
      ],
    } as unknown as NodeFieldDescriptor;

    renderForm([field], { mode: 'a' });

    expect(screen.getByRole('button', { name: /mode/i, expanded: false })).toBeInTheDocument();
    expect(screen.queryByText(/only option/i)).not.toBeInTheDocument();
  });
});

describe('ParameterForm label association', () => {
  it('gives every control an accessible name from its visible label', () => {
    const fields = [
      { name: 'items_path', type: 'text', label: 'Items Path', required: true },
      { name: 'notes', type: 'textarea', label: 'Notes' },
      { name: 'max_chunks', type: 'number', label: 'Max Chunks' },
    ] as unknown as NodeFieldDescriptor[];

    renderForm(fields, {});

    // Queried BY NAME — these all failed before the labels were wired up.
    expect(screen.getByRole('textbox', { name: /items path/i })).toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: /notes/i })).toBeInTheDocument();
    expect(screen.getByRole('spinbutton', { name: /max chunks/i })).toBeInTheDocument();
  });

  it('associates the description so it is announced with the control', () => {
    const fields = [
      {
        name: 'items_path',
        type: 'text',
        label: 'Items Path',
        description: 'Dot path to the item array',
      },
    ] as unknown as NodeFieldDescriptor[];

    renderForm(fields, {});

    expect(screen.getByRole('textbox', { name: /items path/i })).toHaveAccessibleDescription(
      expect.stringContaining('Dot path to the item array')
    );
  });
});

/**
 * A `canvas_node_reference` INSIDE a group must still exclude the node it
 * belongs to.
 *
 * `map-items` declares `processor` as a group, so its node picker is always a
 * group child — the one place `ownInstanceId` was not forwarded. The filter then
 * saw `undefined`, excluded nothing, and the map node appeared in its own
 * processor list. Confirmed live before the fix: selecting `fan_out (n_map1)` as
 * `fan_out`'s own processor committed, and only the deploy refused it.
 */
describe('ParameterForm canvas_node_reference inside a group', () => {
  const processorGroup = (): NodeFieldDescriptor =>
    ({
      name: 'processor',
      type: 'group',
      label: 'Processor',
      required: true,
      children: [
        {
          name: 'node_instance_id',
          type: 'canvas_node_reference',
          label: 'Processor Node',
          required: true,
        },
      ],
    }) as unknown as NodeFieldDescriptor;

  function seedCanvas() {
    useWorkflowStore.getState().actions.setNodes([
      {
        id: 'n_map1',
        type: 'aiNode',
        position: { x: 0, y: 0 },
        data: { alias: 'fan_out', label: 'fan_out', nodeType: 'map-items', category: 'flow' },
      },
      {
        id: 'n_proc1',
        type: 'aiNode',
        position: { x: 200, y: 0 },
        data: {
          alias: 'process_chunk',
          label: 'process_chunk',
          nodeType: 'fault-injector',
          category: 'flow',
        },
      },
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
    ] as any);
  }

  it('never offers the owning map node as its own processor', async () => {
    seedCanvas();
    render(
      <NodeForm
        fields={[processorGroup()]}
        defaultValues={{ processor: {} }}
        onSubmit={vi.fn()}
        ownInstanceId="n_map1"
      />
    );

    await userEvent.click(screen.getByRole('button', { name: /processor node/i }));

    await waitFor(() => expect(screen.getAllByRole('option').length).toBeGreaterThan(0));
    const optionText = screen.getAllByRole('option').map((o) => o.textContent ?? '');

    expect(optionText.some((text) => text.includes('n_proc1'))).toBe(true);
    // The regression: the owning node itself must not be listed at all.
    expect(optionText.some((text) => text.includes('n_map1'))).toBe(false);
  });
});
