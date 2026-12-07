/**
 * An auto-gated proposal (navigate, open_drawer) applies itself once its
 * countdown runs out, however often the view hosting the card re-renders.
 *
 * The countdown used to be re-armed whenever the card was handed a new `onApply`.
 * AssistantChatView builds that callback inline for every proposal, and neither
 * it nor ChatPanel is optimised by the React Compiler, so every re-render of the
 * chat view cleared the timer and started it again. While the view kept
 * re-rendering, the navigation never ran — and the agent, which had proposed it,
 * told the user they were already on the page.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, render } from '@testing-library/react';

import { GenericActionCard, type UiActionData } from '../AssistantActionRenderers';
import type { ResolvedActionCapability } from '../useChatCapabilities';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (k: string, o?: { defaultValue?: string }) => o?.defaultValue ?? k }),
}));
vi.mock('../AssistantThread', () => ({ AssistantThread: () => null }));
vi.mock('../../composer/ModelChip', () => ({ ModelChip: () => null }));
vi.mock('../../composer/ToolsPicker', () => ({ ToolsButton: () => null }));
vi.mock('../PendingPromptSender', () => ({ PendingPromptSender: () => null }));
vi.mock('../../composer/useChatOptions', () => ({
  useChatOptions: () => ({ data: undefined, isPending: false }),
}));
vi.mock('../ChatAgentContext', () => ({
  useChatAgentId: () => 'agent-1',
  useChatRuntimeStatus: () => ({ ready: true, configured: true }),
}));
vi.mock('../../store', () => ({ useActiveSessionId: () => 's1' }));

const NAVIGATE: ResolvedActionCapability = {
  type: 'navigate',
  label: 'Navigate',
  description: '',
  payloadSchema: {},
  plane: 'navigation',
  gate: 'auto',
  autoApplyMs: 3000,
  arrivalPath: null,
  surface: 'inline',
  channel: 'data',
  supersedes: [],
  customRenderer: null,
};

vi.mock('../useChatCapabilities', () => ({
  useChatCapabilities: () => ({ data: { agentId: 'agent-1', mentions: [], actions: [NAVIGATE] } }),
}));

import { AssistantChatView } from '../AssistantChatView';
import { useProposedActionsStore } from '../../store/proposedActionsStore';

const ACTION: UiActionData = {
  actionId: 'a1',
  actionType: 'navigate',
  payload: { target_path: '/assets/abc' },
  summary: 'Open the asset',
};

describe('auto-applied action cards', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    useProposedActionsStore.setState({ bySession: {} });
  });
  afterEach(() => vi.useRealTimers());

  it('apply once when the countdown ends, even if handed a new onApply every second', () => {
    const onApply = vi.fn();
    const { rerender } = render(
      <GenericActionCard data={ACTION} entry={NAVIGATE} onApply={() => onApply()} />
    );
    for (let i = 0; i < 5; i++) {
      act(() => {
        vi.advanceTimersByTime(1000);
      });
      rerender(<GenericActionCard data={ACTION} entry={NAVIGATE} onApply={() => onApply()} />);
    }
    expect(onApply).toHaveBeenCalledTimes(1);
  });

  it('call the latest onApply, not the one from the first render', () => {
    const first = vi.fn();
    const latest = vi.fn();
    const { rerender } = render(
      <GenericActionCard data={ACTION} entry={NAVIGATE} onApply={first} />
    );
    rerender(<GenericActionCard data={ACTION} entry={NAVIGATE} onApply={latest} />);
    act(() => {
      vi.advanceTimersByTime(3000);
    });
    expect(first).not.toHaveBeenCalled();
    expect(latest).toHaveBeenCalledTimes(1);
  });

  it('navigate from the chat view while the view keeps re-rendering', () => {
    const onApplyAction = vi.fn();
    const { rerender } = render(<AssistantChatView onApplyAction={onApplyAction} />);
    act(() => {
      useProposedActionsStore.getState().actions.record('s1', ACTION);
    });
    for (let i = 0; i < 5; i++) {
      act(() => {
        vi.advanceTimersByTime(1000);
      });
      rerender(<AssistantChatView onApplyAction={onApplyAction} />);
    }
    expect(onApplyAction).toHaveBeenCalledTimes(1);
    expect(onApplyAction.mock.calls[0][0]).toMatchObject({
      actionType: 'navigate',
      payload: { target_path: '/assets/abc' },
    });
    expect(useProposedActionsStore.getState().bySession.s1?.[0]?.outcome).toBe('applied');
  });
});
