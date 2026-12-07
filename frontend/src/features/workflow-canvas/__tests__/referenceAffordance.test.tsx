/**
 * The reference affordance has to REACH the field.
 *
 * `upstream` is an optional prop, so forgetting to pass it at a `FieldRenderer`
 * call site type-checks cleanly and the button simply never appears — which is
 * exactly what shipped: the picker was wired end to end except for three call
 * sites, and nothing failed. These tests assert the rendered output instead of
 * the plumbing.
 */

import { describe, it, expect, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ParameterFormHarness as NodeForm } from '../components/node-panel/__tests__/parameterFormHarness';
import type { UpstreamNode } from '../components/ReferencePicker';
import type { NodeFieldDescriptor } from '../api/nodeTypes';

const UPSTREAM: UpstreamNode[] = [
  {
    id: 'n_media_info',
    alias: 'source_media_info',
    label: 'Media Info',
    nodeType: 'media-info',
    kindColor: '#38bdf8',
    fields: [
      { path: 'asset_id', type: 'string', description: 'The asset this ran on' },
      { path: 'technical.duration_seconds', type: 'number', description: 'Duration in seconds' },
    ],
    undeclared: false,
  },
];

const field = (name: string, type: string): NodeFieldDescriptor =>
  ({ name, type, label: name, required: false }) as unknown as NodeFieldDescriptor;

function renderForm(fields: NodeFieldDescriptor[], upstream: UpstreamNode[] | undefined) {
  return render(
    <NodeForm
      fields={fields}
      configSchema={{}}
      defaultValues={{}}
      onSubmit={vi.fn()}
      upstream={upstream}
    />
  );
}

describe('the reference affordance reaches the field', () => {
  it('renders on a text field when the node has upstream producers', () => {
    renderForm([field('source_uri', 'text')], UPSTREAM);
    expect(screen.getByRole('button', { name: /Insert reference/i })).toBeInTheDocument();
  });

  it('renders on a textarea too — 3 shipped references live in one', () => {
    renderForm([field('notes', 'textarea')], UPSTREAM);
    expect(screen.getByRole('button', { name: /Insert reference/i })).toBeInTheDocument();
  });

  it('is absent when the node has nothing upstream to read', () => {
    renderForm([field('source_uri', 'text')], []);
    expect(screen.queryByRole('button', { name: /Insert reference/i })).not.toBeInTheDocument();
  });

  it('is absent when the form is never told about the graph', () => {
    renderForm([field('source_uri', 'text')], undefined);
    expect(screen.queryByRole('button', { name: /Insert reference/i })).not.toBeInTheDocument();
  });

  it('reaches a field nested inside a group', () => {
    const group = {
      name: 'processor',
      type: 'group',
      label: 'Processor',
      children: [field('target', 'text')],
    } as unknown as NodeFieldDescriptor;
    renderForm([group], UPSTREAM);
    // A group child keeps the form field's own affordance.
    expect(screen.getByRole('button', { name: /Insert (a )?reference/i })).toBeInTheDocument();
  });

  it('inserts the reference into the field it belongs to', async () => {
    const user = userEvent.setup();
    renderForm([field('source_uri', 'text')], UPSTREAM);

    await user.click(screen.getByRole('button', { name: /Insert reference/i }));
    await waitFor(() => expect(screen.getByText('asset_id')).toBeInTheDocument());
    await user.click(screen.getByText('asset_id'));

    // A value that is exactly one reference shows as a chip naming the step and path.
    expect(screen.getByRole('group', { name: /Reference: .*asset_id/ })).toBeInTheDocument();
  });
});
