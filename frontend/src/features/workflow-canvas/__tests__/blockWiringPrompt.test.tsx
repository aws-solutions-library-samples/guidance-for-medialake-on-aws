import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { BlockWiringPrompt } from '../components/BlockWiringPrompt';
import type { BlockNeed } from '../utils/blockWiring';

const needs: BlockNeed[] = [
  {
    memberId: 'p',
    memberLabel: 'Resolve Audio',
    handle: 'upstream_result',
    handleLabel: 'Upstream Result',
    candidates: [
      {
        nodeId: 'norm',
        nodeLabel: 'Normalize',
        handle: 'normalized',
        handleLabel: 'Normalized',
        exact: true,
      },
      {
        nodeId: 'trig',
        nodeLabel: 'Trigger',
        handle: 'trigger',
        handleLabel: 'Trigger',
        exact: false,
      },
    ],
  },
  { memberId: 'q', memberLabel: 'Other', handle: 'in', handleLabel: 'In', candidates: [] },
];

describe('BlockWiringPrompt', () => {
  it('pre-selects the best source and connects it in one call', async () => {
    const onConnect = vi.fn();
    render(
      <BlockWiringPrompt
        blockName="Transcribe"
        needs={needs}
        at={{ x: 10, y: 10 }}
        onConnect={onConnect}
        onDismiss={() => {}}
      />
    );
    await userEvent.setup().click(screen.getByRole('button', { name: 'Connect 1' }));
    expect(onConnect).toHaveBeenCalledWith([
      {
        id: 'norm-normalized-p-upstream_result',
        source: 'norm',
        sourceHandle: 'normalized',
        target: 'p',
        targetHandle: 'upstream_result',
      },
    ]);
  });

  it('says plainly when nothing on the canvas fits', () => {
    render(
      <BlockWiringPrompt
        blockName="Transcribe"
        needs={needs}
        at={{ x: 10, y: 10 }}
        onConnect={() => {}}
        onDismiss={() => {}}
      />
    );
    expect(screen.getByText(/Nothing on the canvas can feed this yet/)).toBeInTheDocument();
  });

  it('skip connects nothing', async () => {
    const onConnect = vi.fn();
    const onDismiss = vi.fn();
    render(
      <BlockWiringPrompt
        blockName="Transcribe"
        needs={needs}
        at={{ x: 10, y: 10 }}
        onConnect={onConnect}
        onDismiss={onDismiss}
      />
    );
    await userEvent.setup().click(screen.getByRole('button', { name: 'Skip' }));
    expect(onDismiss).toHaveBeenCalled();
    expect(onConnect).not.toHaveBeenCalled();
  });
});
