/**
 * "Needs your input" is announced when the last message waits on a tool call (the runtime
 * marks the MESSAGE requires-action; tool parts carry no status of their own) and when a
 * save/deploy/run confirm card waits.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, render, screen } from '@testing-library/react';

let state: { thread: { isRunning: boolean; messages: unknown[] } };

vi.mock('@assistant-ui/react', () => ({
  useAuiState: (select: (s: typeof state) => unknown) => select(state),
}));
vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string, o?: { defaultValue?: string }) => o?.defaultValue ?? key }),
}));

import { ThreadLiveRegion } from '../ThreadLiveRegion';
import { confirmToolAction, resetToolConfirms } from '../../runtime/toolConfirm';

const live = () => screen.getByTestId('thread-live-region').textContent;

beforeEach(() => {
  resetToolConfirms();
  state = { thread: { isRunning: false, messages: [{ role: 'user' }] } };
});

describe('ThreadLiveRegion needs-input', () => {
  it('announces a message that waits on a tool call', () => {
    const { rerender } = render(<ThreadLiveRegion />);
    expect(live()).toBe('');
    state = {
      thread: {
        isRunning: true,
        messages: [
          { role: 'user' },
          {
            role: 'assistant',
            content: [{ type: 'tool-call', toolCallId: 'c1' }],
            status: { type: 'requires-action', reason: 'tool-calls' },
          },
        ],
      },
    };
    rerender(<ThreadLiveRegion />);
    expect(live()).toBe('Needs your input');
  });

  it('announces a waiting confirm card', () => {
    render(<ThreadLiveRegion />);
    act(() => {
      void confirmToolAction({
        toolCallId: 't1',
        kind: 'run',
        title: 'Run it',
        details: [],
        approveLabel: 'Go',
      });
    });
    expect(live()).toBe('Needs your input');
  });
});
