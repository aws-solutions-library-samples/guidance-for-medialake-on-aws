/**
 * PendingPromptSender — sends the prompt dock's question into its conversation, once.
 */
import { render } from '@testing-library/react';
import { StrictMode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const append = vi.fn();
const setText = vi.fn();
const threadState = { isLoading: false, isDisabled: false };
vi.mock('@assistant-ui/react', () => ({
  useAui: () => ({ thread: () => ({ append }), composer: () => ({ setText }) }),
  useAuiState: (select: (s: { thread: typeof threadState }) => unknown) =>
    select({ thread: threadState }),
}));
vi.mock('@/utils/logger', () => ({
  logger: { warn: vi.fn(), info: vi.fn(), error: vi.fn(), debug: vi.fn() },
}));

let pending: { sessionId: string; text: string } | null = null;
const takePendingPrompt = vi.fn((id: string) => {
  if (!pending || pending.sessionId !== id) return null;
  const text = pending.text;
  pending = null;
  return text;
});
vi.mock('../../store/chatStore', () => ({
  getChatState: () => ({ pendingPrompt: pending }),
  usePendingPrompt: () => pending,
  useChatActions: () => ({ takePendingPrompt }),
}));

import { PendingPromptSender } from '../PendingPromptSender';

describe('PendingPromptSender', () => {
  beforeEach(() => {
    append.mockReset();
    setText.mockReset();
    takePendingPrompt.mockClear();
    threadState.isLoading = false;
    threadState.isDisabled = false;
    pending = { sessionId: 's-1', text: 'What is new?' };
  });

  it('sends the prompt into its conversation, once, even under StrictMode', () => {
    render(
      <StrictMode>
        <PendingPromptSender sessionId="s-1" optionsSettled />
      </StrictMode>
    );
    expect(append).toHaveBeenCalledTimes(1);
    expect(append).toHaveBeenCalledWith('What is new?');
    expect(pending).toBeNull();
  });

  it('does nothing in another conversation', () => {
    render(<PendingPromptSender sessionId="s-2" optionsSettled />);
    expect(append).not.toHaveBeenCalled();
    expect(pending).not.toBeNull();
  });

  it('waits while the thread loads its history, or the model options are unknown', () => {
    threadState.isLoading = true;
    const { rerender } = render(<PendingPromptSender sessionId="s-1" optionsSettled />);
    expect(append).not.toHaveBeenCalled();
    threadState.isLoading = false;
    rerender(<PendingPromptSender sessionId="s-1" optionsSettled={false} />);
    expect(append).not.toHaveBeenCalled();
    rerender(<PendingPromptSender sessionId="s-1" optionsSettled />);
    expect(append).toHaveBeenCalledTimes(1);
  });

  it('puts the prompt in the composer when the chat cannot send', () => {
    render(<PendingPromptSender sessionId="s-1" optionsSettled blockedReason="No model" />);
    expect(append).not.toHaveBeenCalled();
    expect(setText).toHaveBeenCalledWith('What is new?');
  });

  it('puts the prompt in the composer when the send throws', () => {
    append.mockImplementation(() => {
      throw new Error('not ready');
    });
    render(<PendingPromptSender sessionId="s-1" optionsSettled />);
    expect(setText).toHaveBeenCalledWith('What is new?');
  });
});
