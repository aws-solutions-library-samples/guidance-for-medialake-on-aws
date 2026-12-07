/**
 * Editing a tenant block: rename it, or save a new selection over it.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';

const saveMutate = vi.fn();
const updateMutate = vi.fn();
const TENANT = {
  blockId: 'mine-1',
  name: 'Mine',
  description: 'old',
  origin: 'tenant',
  revision: 3,
  presets: [],
};
vi.mock('../api/blockHooks', () => ({
  useBlocks: () => ({
    data: [TENANT, { blockId: 'sys', name: 'System', origin: 'system', revision: 0, presets: [] }],
  }),
  useSaveBlock: () => ({ mutateAsync: saveMutate, isPending: false }),
  useUpdateBlock: () => ({ mutateAsync: updateMutate, isPending: false }),
}));

import { SaveBlockDialog } from '../components/SaveBlockDialog';
import { EditBlockDialog } from '../components/EditBlockDialog';
import { useWorkflowStore } from '../store';

const wrap = ({ children }: { children: ReactNode }) => (
  <QueryClientProvider client={new QueryClient()}>{children}</QueryClientProvider>
);
const node = (id: string, x: number) =>
  ({
    id,
    type: 'aiNode',
    position: { x, y: 0 },
    data: {
      nodeId: 'wait-for-async-job',
      version: '1.0.0',
      type: 'wait-for-async-job',
      label: id,
      alias: id,
      config: {},
      fieldValues: {},
    },
  }) as never;

beforeEach(() => {
  saveMutate.mockReset().mockResolvedValue({ blockId: 'new', name: 'New' });
  updateMutate.mockReset().mockResolvedValue({ blockId: 'mine-1', name: 'Mine' });
  useWorkflowStore.getState().actions.setNodes([node('a', 0), node('b', 300)]);
  useWorkflowStore
    .getState()
    .actions.setEdges([
      { id: 'e', source: 'a', target: 'b', sourceHandle: 'out', targetHandle: 'in' },
    ]);
});

describe('save over an existing block', () => {
  it('offers only TENANT blocks to replace', async () => {
    render(<SaveBlockDialog isOpen selectedIds={['a', 'b']} onClose={() => {}} />, {
      wrapper: wrap,
    });
    await userEvent.setup().click(screen.getByRole('button', { name: /Save to/i }));
    expect(screen.getByRole('option', { name: /Replace “Mine”/ })).toBeInTheDocument();
    expect(screen.queryByRole('option', { name: /Replace “System”/ })).toBeNull();
  });

  it('replacing PATCHes the new members and edges with the revision it read, and needs no name', async () => {
    const user = userEvent.setup();
    render(<SaveBlockDialog isOpen selectedIds={['a', 'b']} onClose={() => {}} />, {
      wrapper: wrap,
    });
    await user.click(screen.getByRole('button', { name: /Save to/i }));
    await user.click(screen.getByRole('option', { name: /Replace “Mine”/ }));
    await user.click(screen.getByRole('button', { name: 'Replace block' }));

    await waitFor(() => expect(updateMutate).toHaveBeenCalledTimes(1));
    const { blockId, body } = updateMutate.mock.calls[0][0];
    expect(blockId).toBe('mine-1');
    expect(body.members.map((m: { memberId: string }) => m.memberId)).toEqual(['a', 'b']);
    expect(body.edges).toHaveLength(1);
    expect(body.expectedRevision).toBe(3);
    expect(body.name).toBeUndefined(); // kept unless typed
    expect(saveMutate).not.toHaveBeenCalled();
  });
});

describe('EditBlockDialog', () => {
  it('saves a rename with the revision it read, and is disabled until something changes', async () => {
    const user = userEvent.setup();
    render(<EditBlockDialog block={TENANT as never} onClose={() => {}} />, { wrapper: wrap });
    const save = screen.getByRole('button', { name: 'Save' });
    expect(save).toBeDisabled();
    const name = screen.getByRole('textbox', { name: /Name/ });
    await user.clear(name);
    await user.type(name, 'Renamed');
    await user.click(save);
    await waitFor(() => expect(updateMutate).toHaveBeenCalledTimes(1));
    expect(updateMutate.mock.calls[0][0]).toEqual({
      blockId: 'mine-1',
      body: { name: 'Renamed', description: 'old', expectedRevision: 3 },
    });
  });
});
