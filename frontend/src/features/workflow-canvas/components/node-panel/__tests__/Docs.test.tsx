/**
 * Docs: Outputs from the draft (fires, links, fields with Copy under the draft's
 * Reference name, the failure port) and the Change Log (newest first, the pinned
 * version marked, newer ones under Update available, a load error with Retry).
 */

import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type { NodeConnection, NodeFieldDescriptor } from '../../../api/nodeTypes';
import { DocsOutputs } from '../DocsOutputs';
import { DocsChangeLog } from '../DocsChangeLog';
import { compareSemver } from '../panelText';

const versionsQuery = vi.hoisted(() => ({
  current: { data: undefined as unknown, isLoading: false, isError: false, refetch: vi.fn() },
}));
vi.mock('../../../api/nodeHooks', () => ({ useNodeVersions: () => versionsQuery.current }));

const PARAMS = [
  { name: 'modality', label: 'Modality', type: 'select', required: true, default: 'image' },
] as NodeFieldDescriptor[];

const OUTPUTS: NodeConnection[] = [
  {
    name: 'embeddings',
    kinds: ['data'],
    firesWhen: { field: 'modality', equals: 'text' },
    outputSchema: [
      { path: 'vectors', type: 'array', description: 'One vector per input' },
      { path: 'model_id', type: 'string', description: 'The model used' },
    ],
  },
  { name: 'job_handle', kinds: ['job'], firesWhen: { not: { field: 'modality', equals: 'text' } } },
  { name: 'failure', kinds: ['error'] },
];

function renderOutputs(values: Record<string, unknown>, onChangeField = vi.fn()) {
  render(
    <DocsOutputs
      outputs={OUTPUTS}
      parameters={PARAMS}
      values={values}
      defaults={{ modality: 'image' }}
      alias="embed_main"
      linkedTo={(port) => (port === 'job_handle' ? ['Wait for async job'] : [])}
      onChangeField={onChangeField}
    />
  );
  return onChangeField;
}

const port = (name: string) => document.querySelector(`[data-port="${name}"]`) as HTMLElement;

describe('DocsOutputs', () => {
  it('says which port fires for the draft, with Change <field>', async () => {
    const user = userEvent.setup();
    const onChangeField = renderOutputs({ modality: 'image' });
    expect(within(port('embeddings')).getByText('Does not fire')).toBeInTheDocument();
    expect(within(port('job_handle')).getByText('Fires')).toBeInTheDocument();
    await user.click(within(port('embeddings')).getByRole('button', { name: 'Change Modality' }));
    expect(onChangeField).toHaveBeenCalledWith('modality');
  });

  it('follows the draft, not the saved value', () => {
    renderOutputs({ modality: 'text' });
    expect(within(port('embeddings')).getByText('Fires')).toBeInTheDocument();
  });

  it('lists what each port is linked to', () => {
    renderOutputs({ modality: 'image' });
    expect(
      within(port('job_handle')).getByText('Linked to Wait for async job')
    ).toBeInTheDocument();
    expect(within(port('embeddings')).getByText('Not linked')).toBeInTheDocument();
  });

  it('copies each field under the draft Reference name, and notes a list is copied whole', () => {
    renderOutputs({ modality: 'text' });
    expect(
      within(port('embeddings')).getByRole('button', {
        name: /\{\{nodes\.embed_main\.output\.vectors\}\}/,
      })
    ).toBeInTheDocument();
    expect(within(port('embeddings')).getByText(/A list is referenced whole/)).toBeInTheDocument();
  });

  it('says a port declares no fields, and the failure port carries the error fields', () => {
    renderOutputs({ modality: 'image' });
    expect(
      within(port('job_handle')).getByText('This output declares no fields.')
    ).toBeInTheDocument();
    expect(within(port('failure')).getByText(/platform's error fields/)).toBeInTheDocument();
  });
});

describe('DocsChangeLog', () => {
  const v = (version: string, extra = {}) => ({ nodeId: 'n', version, createdAt: '', ...extra });

  it('lists newest first, marks the current version and puts newer ones under Update available', () => {
    versionsQuery.current = {
      ...versionsQuery.current,
      data: [v('1.2.0'), v('2.0.0', { changeKind: 'breaking', breaking: true }), v('1.10.0')],
    };
    render(<DocsChangeLog nodeId="n" currentVersion="1.10.0" />);
    const update = screen.getByRole('region', { name: 'Update available' });
    expect(
      within(update)
        .getAllByRole('listitem')
        .map((li) => li.getAttribute('data-version'))
    ).toEqual(['2.0.0']);
    const all = Array.from(document.querySelectorAll('[data-version]')).map((li) =>
      li.getAttribute('data-version')
    );
    expect(all).toEqual(['2.0.0', '1.10.0', '1.2.0']);
    const current = document.querySelector('[data-version="1.10.0"]') as HTMLElement;
    expect(within(current).getByText('Used by this step')).toBeInTheDocument();
  });

  it('shows a load error with Retry', async () => {
    const user = userEvent.setup();
    const refetch = vi.fn();
    versionsQuery.current = { data: undefined, isLoading: false, isError: true, refetch };
    render(<DocsChangeLog nodeId="n" currentVersion="1.0.0" />);
    expect(screen.getByRole('alert')).toHaveTextContent("Couldn't load versions.");
    await user.click(screen.getByRole('button', { name: 'Retry' }));
    expect(refetch).toHaveBeenCalled();
  });
});

describe('compareSemver', () => {
  it.each([
    ['1.10.0', '1.2.0', 1],
    ['2.0.0', '2.0.0', 0],
    ['1.0', '1.0.1', -1],
  ])('%s vs %s', (a, b, sign) => {
    expect(Math.sign(compareSemver(a, b))).toBe(sign);
  });
});
