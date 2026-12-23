/**
 * Answering a save/deploy/run confirm card unmounts the card, and the focus it held would
 * drop to <body>. The thread hands it to the composer's text box instead, so a keyboard user
 * keeps their place. A focus the person put somewhere else is left alone.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

vi.mock('@assistant-ui/react', () => ({
  useAui: () => ({
    composer: () => ({ setText: vi.fn(), send: vi.fn() }),
    thread: () => ({ cancelRun: vi.fn() }),
  }),
  useAuiState: (select: (s: unknown) => unknown) =>
    select({ composer: { text: '' }, thread: { isRunning: true } }),
}));
vi.mock('../../runtime/turnController', () => ({ stopServerRun: vi.fn(async () => undefined) }));
vi.mock('../../store', () => ({ useActiveSessionId: () => 's-1' }));
vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string, o?: { defaultValue?: string }) => o?.defaultValue ?? key }),
}));

import {
  answerToolAction,
  confirmToolAction,
  resetToolConfirms,
  usePendingConfirm,
} from '../../runtime/toolConfirm';
import { ThreadComposer } from '../ThreadComposer';

const client = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false } } });

/** Stands in for ToolConfirmCard: shown while the call waits, gone once it is answered. */
function Card() {
  const pending = usePendingConfirm('t1');
  return pending ? (
    <button type="button" onClick={() => answerToolAction('t1', true)}>
      Go
    </button>
  ) : null;
}

function renderThread() {
  return render(
    <QueryClientProvider client={client}>
      <input aria-label="elsewhere" />
      <Card />
      <ThreadComposer density="comfortable" />
    </QueryClientProvider>
  );
}

function ask() {
  act(() => {
    void confirmToolAction({
      toolCallId: 't1',
      kind: 'run',
      title: 'Run it',
      details: [],
      approveLabel: 'Go',
    });
  });
}

beforeEach(() => resetToolConfirms());

describe('focus after a confirm card is answered', () => {
  it('lands in the composer text box, not on the body', async () => {
    const user = userEvent.setup();
    renderThread();
    ask();
    await user.click(screen.getByRole('button', { name: 'Go' }));
    expect(screen.queryByRole('button', { name: 'Go' })).toBeNull();
    expect(screen.getByRole('textbox', { name: 'MENTIONS.INPUT_LABEL' })).toHaveFocus();
  });

  it('leaves a focus the person moved elsewhere alone', async () => {
    renderThread();
    ask();
    screen.getByRole('textbox', { name: 'elsewhere' }).focus();
    act(() => answerToolAction('t1', false));
    expect(screen.getByRole('textbox', { name: 'elsewhere' })).toHaveFocus();
  });
});
