/** The interrupt page. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

const getMock = vi.fn();
const postMock = vi.fn();
vi.mock('@/shared/api', () => ({
  api: { get: (...a: unknown[]) => getMock(...a), post: (...a: unknown[]) => postMock(...a) },
}));
vi.mock('@assistant-ui/react-ag-ui', () => ({
  useAgUiSubmitInterruptResponses: () => {
    throw new Error('no AG-UI runtime on the interrupt page');
  },
}));
vi.mock('@tanstack/react-router', () => ({
  Link: ({ children, params }: { children: React.ReactNode; params: { sessionId: string } }) => (
    <a href={`/chat/${params.sessionId}`}>{children}</a>
  ),
}));
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (_k: string, o?: Record<string, unknown>) =>
      String(o?.defaultValue ?? _k).replace(/\{\{(\w+)\}\}/g, (_m, n) => String(o?.[n] ?? '')),
  }),
}));

import { InterruptPage } from '../InterruptPage';

const wrap = (ui: React.ReactNode) =>
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      {ui}
    </QueryClientProvider>
  );

const httpError = (status: number) => Object.assign(new Error(`HTTP ${status}`), { status });

function routes(map: Record<string, unknown>) {
  getMock.mockImplementation(async (url: string) => {
    const hit = map[url];
    if (hit instanceof Error) throw hit;
    if (hit === undefined) throw httpError(404);
    return { data: hit };
  });
}

const interrupt = (over: Record<string, unknown> = {}) => ({
  interruptId: 'act-1',
  runId: 'run-1',
  kind: 'approval',
  status: 'open',
  message: 'Tag 3 assets',
  expiresAt: '2099-01-01T00:00:00Z',
  ...over,
});

describe('InterruptPage', () => {
  beforeEach(() => {
    getMock.mockReset();
    postMock.mockReset();
  });

  it.each([403, 404])('says only that the request is not available on %s', async (status) => {
    routes({ 'agents/interrupts/act-1': httpError(status) });
    wrap(<InterruptPage interruptId="act-1" />);
    expect(await screen.findByText("This request isn't available to you.")).toBeInTheDocument();
    expect(screen.queryByText('Tag 3 assets')).not.toBeInTheDocument();
  });

  it('decides an approval and says the chat continues when its owner opens it', async () => {
    routes({
      'agents/interrupts/act-1': interrupt(),
      'agents/runs/run-1': { id: 'run-1', kind: 'chat', sessionId: 's-1' },
      'agents/actions/act-1': { id: 'act-1', status: 'awaiting-approval' },
    });
    postMock.mockResolvedValue({ data: { runId: 'run-1', resume: 'run-input' } });
    wrap(<InterruptPage interruptId="act-1" />);

    await userEvent.click(await screen.findByRole('button', { name: 'Approve' }));

    expect(
      await screen.findByText('Decision saved. The chat continues when its owner opens it.')
    ).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Open the chat' })).toHaveAttribute(
      'href',
      '/chat/s-1'
    );
    expect(postMock.mock.calls[0][0]).toBe('agents/actions/act-1/decision');
  });

  it('says the run continues when the resume worker takes it', async () => {
    routes({
      'agents/interrupts/act-1': interrupt(),
      'agents/runs/run-1': { id: 'run-1', kind: 'task', sessionId: null },
      'agents/actions/act-1': { id: 'act-1', status: 'awaiting-approval' },
    });
    postMock.mockResolvedValue({ data: { runId: 'run-1', resume: 'resume-worker' } });
    wrap(<InterruptPage interruptId="act-1" />);
    await userEvent.click(await screen.findByRole('button', { name: 'Deny' }));
    expect(await screen.findByText('Decision saved. The run continues.')).toBeInTheDocument();
  });

  it('sends an input answer for a run outside a chat, with a key', async () => {
    routes({
      'agents/interrupts/int-9': interrupt({
        interruptId: 'int-9',
        kind: 'input',
        message: 'Which one?',
      }),
      'agents/runs/run-1': { id: 'run-1', kind: 'task', sessionId: null },
    });
    postMock.mockResolvedValue({ data: {} });
    wrap(<InterruptPage interruptId="int-9" />);

    await userEvent.type(await screen.findByLabelText(/Your answer/), 'the second');
    await userEvent.click(screen.getByRole('button', { name: 'Send answer' }));

    await waitFor(() => expect(postMock).toHaveBeenCalled());
    const [url, body, options] = postMock.mock.calls[0];
    expect(url).toBe('agents/runs/run-1/input');
    expect(body).toEqual({ kind: 'message', interruptId: 'int-9', text: 'the second' });
    expect(options.headers['Idempotency-Key']).toBeTruthy();
  });

  it('keeps the form and says so when the answer fails', async () => {
    routes({
      'agents/interrupts/int-9': interrupt({ interruptId: 'int-9', kind: 'input' }),
      'agents/runs/run-1': { id: 'run-1', kind: 'task', sessionId: null },
    });
    postMock.mockRejectedValue(httpError(500));
    wrap(<InterruptPage interruptId="int-9" />);
    await userEvent.type(await screen.findByLabelText(/Your answer/), 'x');
    await userEvent.click(screen.getByRole('button', { name: 'Send answer' }));
    expect(await screen.findByRole('alert')).toHaveTextContent("The answer wasn't sent.");
    expect(screen.getByRole('button', { name: 'Send answer' })).toBeInTheDocument();
  });

  it('points an input on a chat run to the chat', async () => {
    routes({
      'agents/interrupts/int-9': interrupt({ interruptId: 'int-9', kind: 'input' }),
      'agents/runs/run-1': { id: 'run-1', kind: 'chat', sessionId: 's-1' },
    });
    wrap(<InterruptPage interruptId="int-9" />);
    expect(await screen.findByText('Answer this in the chat.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Send answer' })).not.toBeInTheDocument();
  });

  it('shows a closed request read-only', async () => {
    routes({ 'agents/interrupts/act-1': interrupt({ status: 'expired' }) });
    wrap(<InterruptPage interruptId="act-1" />);
    expect(await screen.findByText('This request expired.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Approve' })).not.toBeInTheDocument();
  });
});
