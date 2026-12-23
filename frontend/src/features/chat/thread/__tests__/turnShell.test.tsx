/**
 * The turn's fold. A step that needs the person, or has failed, opens the turn by itself
 * and the card stays mounted; the person cannot fold a turn that is waiting on them.
 */
import type { ComponentProps } from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

let state: { thread: { messages: unknown[] } };

vi.mock('@assistant-ui/react', () => ({
  useAuiState: (select: (s: typeof state) => unknown) => select(state),
}));
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, o?: Record<string, unknown>) =>
      String(o?.defaultValue ?? key).replace(/\{\{(\w+)\}\}/g, (_m, name) => String(o?.[name])),
  }),
}));
vi.mock('../../runtime/ChatAssetCard', () => ({
  ChatAssetCard: () => null,
  assetIdsIn: () => [],
}));
vi.mock('../../runtime/toolConfirm', () => ({ usePendingConfirm: () => undefined }));
vi.mock('@/features/search/graph', () => ({
  GraphResultView: () => null,
  graphResultFrom: () => null,
}));

import { TurnShell, useTurnAttention, useTurnFold } from '../TurnShell';
import { ToolStep } from '../ToolStep';

const tool = (over: Record<string, unknown> = {}) => ({
  type: 'tool-call',
  status: { type: 'complete' },
  ...over,
});

beforeEach(() => {
  state = { thread: { messages: [{ content: [tool(), tool()] }] } };
});

function Probe() {
  const { open } = useTurnFold();
  return <p data-testid="probe">{open ? 'open' : 'folded'}</p>;
}

function NeedsPerson() {
  useTurnAttention('call-1', true);
  return <p>approval card</p>;
}

describe('TurnShell', () => {
  it('is folded when done, opens on demand, and keeps its children mounted', async () => {
    render(
      <TurnShell indices={[0]}>
        <Probe />
      </TurnShell>
    );
    const toggle = screen.getByRole('button', { name: 'Worked · 2 steps' });
    expect(screen.getByTestId('probe').textContent).toBe('folded');
    await userEvent.click(toggle);
    expect(screen.getByTestId('probe').textContent).toBe('open');
  });

  it('is open while a step runs and when a step failed', () => {
    state.thread.messages = [{ content: [tool({ status: { type: 'running' } })] }];
    const { unmount } = render(
      <TurnShell indices={[0]}>
        <Probe />
      </TurnShell>
    );
    expect(screen.getByTestId('probe').textContent).toBe('open');
    // the mocked t has no plural rules: it answers with the default text
    expect(screen.getByRole('button', { name: 'Working · 1 steps' })).toBeInTheDocument();
    unmount();

    state.thread.messages = [{ content: [tool({ isError: true }), tool()] }];
    render(
      <TurnShell indices={[0]}>
        <Probe />
      </TurnShell>
    );
    expect(screen.getByTestId('probe').textContent).toBe('open');
    expect(screen.getByRole('status').textContent).toContain('1 failed');
  });

  it('a step that needs the person opens the turn and cannot be folded', async () => {
    render(
      <TurnShell indices={[0]}>
        <Probe />
        <NeedsPerson />
      </TurnShell>
    );
    expect(screen.getByTestId('probe').textContent).toBe('open');
    expect(screen.getByText('approval card')).toBeInTheDocument();
    const toggle = screen.getByRole('button', { name: 'Worked · 2 steps' });
    expect(toggle).toBeDisabled();
    await userEvent.click(toggle);
    expect(screen.getByTestId('probe').textContent).toBe('open');
  });

  it('says how long the turn worked when the runtime reported it', () => {
    state.thread.messages = [
      { content: [tool()], metadata: { timing: { totalStreamTime: 12_400 } } },
    ];
    render(
      <TurnShell indices={[0]}>
        <Probe />
      </TurnShell>
    );
    expect(screen.getByRole('button', { name: 'Worked for 12 s · 1 steps' })).toBeInTheDocument();
  });
});

describe('an approval inside a folded turn', () => {
  it('stays mounted, shows itself and holds the turn open', () => {
    const respondToApproval = vi.fn();
    render(
      <TurnShell indices={[0]}>
        <Probe />
        <ToolStep
          {...({
            type: 'tool-call',
            toolCallId: 'call-1',
            toolName: 'medialake-api___update_asset_details',
            args: { asset_id: 'abc-123' },
            argsText: '{"asset_id":"abc-123"}',
            result: undefined,
            isError: false,
            status: { type: 'requires-action', reason: 'tool-calls' },
            approval: { id: 'appr-1' },
            respondToApproval,
          } as unknown as ComponentProps<typeof ToolStep>)}
        />
      </TurnShell>
    );
    expect(screen.getByTestId('probe').textContent).toBe('open');
    expect(screen.getByRole('button', { name: 'Approve' })).toBeVisible();
    expect(screen.getByRole('button', { name: 'Worked · 2 steps' })).toBeDisabled();
  });
});
