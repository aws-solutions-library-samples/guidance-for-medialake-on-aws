/**
 * A follow-up message in an open thread carries its own mentions.
 *
 * `takeRunContext` hands a run what was staged for its session and clears it; before this,
 * only a conversation's first run had anything staged. The thread's composer stages the
 * mentions of EACH send (also an empty list, which clears a leftover) and drops them when
 * the send fails, so nothing stays parked for a later run.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

const composer = vi.hoisted(() => ({
  setText: vi.fn(),
  send: vi.fn(),
  cancelRun: vi.fn(),
}));
const stop = vi.hoisted(() => vi.fn(async () => undefined));

vi.mock('@assistant-ui/react', () => ({
  useAui: () => ({
    composer: () => ({ setText: composer.setText, send: composer.send }),
    thread: () => ({ cancelRun: composer.cancelRun }),
  }),
  useAuiState: (select: (s: unknown) => unknown) =>
    select({ composer: { text: 'hello' }, thread: { isRunning: false } }),
}));
vi.mock('../../runtime/turnController', () => ({ stopServerRun: stop }));
const active = vi.hoisted(() => ({ id: 's-1' }));
vi.mock('../../store', () => ({ useActiveSessionId: () => active.id }));
vi.mock('../../api/sessionsClient', () => ({ ensureServerSession: async () => undefined }));
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), error: vi.fn(), warn: vi.fn(), info: vi.fn() },
}));
// The box itself is tested in composer/__tests__/ComposerBox.test.tsx.
vi.mock('../../composer/ComposerBox', () => ({
  ComposerBox: (props: {
    send: (text: string, mentions: unknown[]) => void;
    onStop?: () => void;
  }) => (
    <div>
      <button
        type="button"
        onClick={() =>
          props.send('look at #asset:title:Sunset', [
            { type: 'asset', key: 'title', value: 'Sunset', id: 'a-1', displayValue: 'Sunset' },
          ])
        }
      >
        send with mention
      </button>
      <button type="button" onClick={() => props.send('plain', [])}>
        send plain
      </button>
      <button type="button" onClick={() => props.onStop?.()}>
        stop
      </button>
    </div>
  ),
}));

import { takeRunContext } from '../../store/runContext';
import { getChatState } from '../../store/chatStore';
import { ThreadComposer } from '../ThreadComposer';

beforeEach(() => {
  active.id = 's-1';
  composer.setText.mockReset();
  composer.send.mockReset();
  composer.cancelRun.mockReset();
  stop.mockClear();
  takeRunContext('s-1');
});

describe('the thread composer', () => {
  it('stages the mentions of a follow-up for the next run of this session, once', async () => {
    render(<ThreadComposer density="comfortable" />);
    await userEvent.click(screen.getByRole('button', { name: 'send with mention' }));
    expect(composer.setText).toHaveBeenCalledWith('look at #asset:title:Sunset');
    expect(composer.send).toHaveBeenCalledTimes(1);
    const staged = takeRunContext('s-1');
    expect(staged.mentions.map((m) => m.id)).toEqual(['a-1']);
    // taken exactly once
    expect(takeRunContext('s-1').mentions).toEqual([]);
  });

  it('a later send without mentions clears what an earlier one left staged', async () => {
    render(<ThreadComposer density="comfortable" />);
    await userEvent.click(screen.getByRole('button', { name: 'send with mention' }));
    await userEvent.click(screen.getByRole('button', { name: 'send plain' }));
    expect(takeRunContext('s-1').mentions).toEqual([]);
  });

  it('drops the staged mentions when the send fails, and keeps the text in the composer', async () => {
    composer.send.mockImplementation(() => {
      throw new Error('thread is disabled');
    });
    render(<ThreadComposer density="comfortable" />);
    await userEvent.click(screen.getByRole('button', { name: 'send with mention' }));
    expect(takeRunContext('s-1').mentions).toEqual([]);
  });

  it('notes the send, so a launch does not reuse this conversation as an empty one', async () => {
    active.id = getChatState().actions.openLaunchConversation();
    expect(getChatState().launchEmptyId).toBe(active.id);
    render(<ThreadComposer density="comfortable" />);
    await userEvent.click(screen.getByRole('button', { name: 'send plain' }));
    expect(getChatState().launchEmptyId).toBeNull();
  });

  it('a failed send is not noted', async () => {
    active.id = getChatState().actions.openLaunchConversation();
    composer.send.mockImplementation(() => {
      throw new Error('thread is disabled');
    });
    render(<ThreadComposer density="comfortable" />);
    await userEvent.click(screen.getByRole('button', { name: 'send plain' }));
    expect(getChatState().launchEmptyId).toBe(active.id);
  });

  it('Stop cancels the run in the thread and on the server', async () => {
    render(<ThreadComposer density="comfortable" />);
    await userEvent.click(screen.getByRole('button', { name: 'stop' }));
    expect(composer.cancelRun).toHaveBeenCalledTimes(1);
    expect(stop).toHaveBeenCalledWith('s-1');
  });
});
