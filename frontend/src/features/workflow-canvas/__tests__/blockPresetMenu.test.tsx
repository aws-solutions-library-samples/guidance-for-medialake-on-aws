/**
 * The preset chip must actually OPEN its menu. The first version rendered a plain
 * <button> as the trigger, which React Aria's MenuTrigger does not wire: it looked
 * right and opened nothing. Pinned by clicking it.
 */
import { describe, it, expect, vi } from 'vitest';
import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

vi.mock('../api/blockHooks', () => ({
  useBlocks: () => ({
    data: [
      {
        blockId: 't2m',
        name: 'Transcribe to metadata',
        origin: 'system',
        revision: 0,
        members: [
          { memberId: 'm1', nodeType: 'presign-url' },
          { memberId: 'm2', nodeType: 'transcribe-audio' },
        ],
        presets: [
          {
            presetId: 'interview',
            name: 'Interview',
            description: 'Who said what',
            // Sets m2 only: m1 must still be named as on this preset.
            members: { m2: { configuration: { maxSpeakers: '4' } } },
          },
        ],
      },
    ],
  }),
  useUpdateBlock: () => ({ mutateAsync: vi.fn(), isPending: false }),
}));

import { BlockPresetControl } from '../components/BlockPresetControl';
import { useWorkflowStore } from '../store/workflowStore';

describe('BlockPresetControl', () => {
  it('opens its menu when clicked', async () => {
    render(
      <QueryClientProvider client={new QueryClient()}>
        <BlockPresetControl blockInstanceId="i" sourceBlockId="t2m" />
      </QueryClientProvider>
    );
    await userEvent
      .setup()
      .click(screen.getByRole('button', { name: /Presets for Transcribe to metadata/ }));
    expect(await screen.findByRole('menuitem', { name: /Interview/ })).toBeInTheDocument();
  });

  it('names the preset once applied, even though it changes only some members', async () => {
    const member = (id: string, nodeId: string, memberId: string) =>
      ({
        id,
        type: 'aiNode',
        position: { x: 0, y: 0 },
        data: { label: id, nodeId, blockInstanceId: 'i', blockMemberId: memberId, fieldValues: {} },
      }) as never;
    useWorkflowStore
      .getState()
      .actions.setNodes([member('a', 'presign-url', 'm1'), member('b', 'transcribe-audio', 'm2')]);
    render(
      <QueryClientProvider client={new QueryClient()}>
        <BlockPresetControl blockInstanceId="i" sourceBlockId="t2m" />
      </QueryClientProvider>
    );
    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: /Presets for/ }));
    await user.click(await screen.findByRole('menuitem', { name: /Interview/ }));
    expect(await screen.findByRole('button', { name: /Presets for/ })).toHaveTextContent(
      'Interview'
    );
    const byId = Object.fromEntries(useWorkflowStore.getState().nodes.map((n) => [n.id, n.data]));
    expect(byId.b.fieldValues).toMatchObject({ maxSpeakers: '4' });
    expect(byId.a.blockPresetId).toBe('interview');
  });

  it('says "edited" once a member changes by hand, and not after undoing it', async () => {
    const member = (id: string, nodeId: string, memberId: string) =>
      ({
        id,
        type: 'aiNode',
        position: { x: 0, y: 0 },
        data: { label: id, nodeId, blockInstanceId: 'i', blockMemberId: memberId, fieldValues: {} },
      }) as never;
    const store = useWorkflowStore.getState().actions;
    store.setNodes([member('a', 'presign-url', 'm1'), member('b', 'transcribe-audio', 'm2')]);
    render(
      <QueryClientProvider client={new QueryClient()}>
        <BlockPresetControl blockInstanceId="i" sourceBlockId="t2m" />
      </QueryClientProvider>
    );
    const user = userEvent.setup();
    const chip = () => screen.getByRole('button', { name: /Presets for/ });
    await user.click(chip());
    await user.click(await screen.findByRole('menuitem', { name: /Interview/ }));
    await waitFor(() => expect(chip()).toHaveTextContent(/^Interview$/));

    act(() => store.updateNodesData([{ id: 'b', data: { fieldValues: { maxSpeakers: '6' } } }]));
    await waitFor(() => expect(chip()).toHaveTextContent('Interview · edited'));

    act(() => store.updateNodesData([{ id: 'b', data: { fieldValues: { maxSpeakers: '4' } } }]));
    await waitFor(() => expect(chip()).toHaveTextContent(/^Interview$/));
  });
});
