/**
 * Answering an approval card takes its buttons away, and the focus they held would drop to
 * <body>. The thread hands it to the message box instead, for both approval cards: the tool
 * approval (Approve / Decline, answered through the runtime) and the server's action
 * approval (Approve / Deny, decided and then resumed). A focus the person moved elsewhere in
 * between is left alone.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { useEffect, useState, type ComponentProps } from 'react';

const h = vi.hoisted(() => ({ running: false }));
vi.mock('@assistant-ui/react', () => ({
  useAui: () => ({
    composer: () => ({ setText: vi.fn(), send: vi.fn() }),
    thread: () => ({ cancelRun: vi.fn() }),
  }),
  useAuiState: (select: (s: unknown) => unknown) =>
    select({ composer: { text: '' }, thread: { isRunning: h.running } }),
}));
const getMock = vi.fn();
const postMock = vi.fn();
const resumeMock = vi.fn().mockResolvedValue(undefined);
vi.mock('@/shared/api', () => ({
  api: { get: (...a: unknown[]) => getMock(...a), post: (...a: unknown[]) => postMock(...a) },
}));
vi.mock('@assistant-ui/react-ag-ui', () => ({ useAgUiSubmitInterruptResponses: () => resumeMock }));
// The composer's "Use a prompt" dialog reads the prompt catalog; it is tested in
// composerUsePrompt.test.tsx and stays closed here.
vi.mock('../../composer/UsePromptDialog', () => ({ UsePromptDialog: () => null }));
vi.mock('../../runtime/turnController', () => ({ stopServerRun: vi.fn(async () => undefined) }));
vi.mock('../../store', () => ({ useActiveSessionId: () => 's-1' }));
vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string, o?: { defaultValue?: string }) => o?.defaultValue ?? key }),
}));

import { ToolApprovalCard } from '../../runtime/ToolApprovalCard';
import { ApprovalCard } from '../../parts/InterruptCards';
import { ThreadComposer } from '../ThreadComposer';

type ToolProps = ComponentProps<typeof ToolApprovalCard>;

/** The runtime's part: open until answered, then it carries the answer. */
function ToolCard() {
  const [approval, setApproval] = useState<{ id: string; approved?: boolean }>({ id: 'a1' });
  const props = {
    type: 'tool-call',
    toolCallId: 'c1',
    toolName: 'medialake-api___update_asset_details',
    args: { asset_id: 'x' },
    argsText: '{}',
    status: { type: 'requires-action', reason: 'tool-calls' },
    approval,
    respondToApproval: async ({ approved }: { approved: boolean }) => {
      await Promise.resolve();
      setApproval({ id: 'a1', approved });
    },
  } as unknown as ToolProps;
  return <ToolApprovalCard {...props} />;
}

const serverPart = {
  id: 'p1',
  type: 'media.approval',
  version: '1.0.0',
  payload: { interruptId: 'act-1', actionId: 'act-1', summary: 'Tag 3 assets' },
};

function renderThread(card: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <input aria-label="elsewhere" />
      {card}
      <ThreadComposer density="comfortable" />
    </QueryClientProvider>
  );
}

const messageBox = () => screen.getByRole('textbox', { name: 'MENTIONS.INPUT_LABEL' });

beforeEach(() => {
  h.running = false;
  let status = 'pending';
  getMock.mockReset().mockImplementation(async () => ({ data: { id: 'act-1', status } }));
  postMock.mockReset().mockImplementation(async (_url: string, body: { decision: string }) => {
    status = body.decision === 'approve' ? 'approved' : 'rejected';
    return { data: {} };
  });
  resumeMock.mockClear();
});

describe('focus after an approval card is answered', () => {
  it.each(['Approve', 'Decline'])('tool approval, %s: lands in the message box', async (name) => {
    const user = userEvent.setup();
    renderThread(<ToolCard />);
    await user.click(screen.getByRole('button', { name }));
    await waitFor(() => expect(screen.queryByRole('button', { name })).toBeNull());
    // The hand-off is an effect after the card's last commit; React flushes it on its own time.
    await waitFor(() => expect(messageBox()).toHaveFocus());
  });

  it.each(['Approve', 'Deny'])('server approval, %s: lands in the message box', async (name) => {
    const user = userEvent.setup();
    renderThread(<ApprovalCard part={serverPart} />);
    await user.click(await screen.findByRole('button', { name }));
    await waitFor(() => expect(screen.queryByRole('button', { name })).toBeNull());
    await waitFor(() => expect(resumeMock).toHaveBeenCalled());
    // The hand-off is an effect after the card's last commit; React flushes it on its own time.
    await waitFor(() => expect(messageBox()).toHaveFocus());
  });

  it('tool approval answered while the run is still closing: lands there once it is sent', async () => {
    const user = userEvent.setup();
    h.running = true;
    const view = renderThread(<ToolCard />);
    await user.click(screen.getByRole('button', { name: 'Decline' }));
    expect(screen.getByRole('button', { name: 'Working…' })).toBeInTheDocument();
    h.running = false;
    view.rerender(
      <QueryClientProvider client={new QueryClient()}>
        <input aria-label="elsewhere" />
        <ToolCard />
        <ThreadComposer density="comfortable" />
      </QueryClientProvider>
    );
    await waitFor(() =>
      expect(screen.queryByRole('button', { name: /Decline|Working/ })).toBeNull()
    );
    // The hand-off is an effect after the card's last commit; React flushes it on its own time.
    await waitFor(() => expect(messageBox()).toHaveFocus());
  });

  it('a waiting card that goes unanswered (a thread switch) takes no focus', async () => {
    let drop: () => void = () => undefined;
    function Shown() {
      const [shown, setShown] = useState(true);
      useEffect(() => {
        drop = () => setShown(false);
      }, []);
      return shown ? <ToolCard /> : null;
    }
    renderThread(<Shown />);
    act(() => (document.activeElement as HTMLElement | null)?.blur());
    act(() => drop());
    await act(async () => {});
    expect(messageBox()).not.toHaveFocus();
  });

  it('an answered card the thread then draws as a plain step hands the focus over', async () => {
    const user = userEvent.setup();
    let release: () => void = () => undefined;
    function Step() {
      const [gone, setGone] = useState(false);
      useEffect(() => {
        release = () => setGone(true);
      }, []);
      return gone ? <p>step</p> : <ToolCard />;
    }
    h.running = true; // the decision is held, so the card is still open when it goes
    renderThread(<Step />);
    await user.click(screen.getByRole('button', { name: 'Decline' }));
    act(() => (document.activeElement as HTMLElement | null)?.blur());
    act(() => release());
    await waitFor(() => expect(messageBox()).toHaveFocus());
  });

  it('leaves a focus the person moved elsewhere alone', async () => {
    renderThread(<ApprovalCard part={serverPart} />);
    const deny = await screen.findByRole('button', { name: 'Deny' });
    act(() => deny.focus());
    screen.getByRole('textbox', { name: 'elsewhere' }).focus();
    await act(async () => {
      deny.click();
    });
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Deny' })).toBeNull());
    await act(async () => {});
    expect(screen.getByRole('textbox', { name: 'elsewhere' })).toHaveFocus();
  });
});
