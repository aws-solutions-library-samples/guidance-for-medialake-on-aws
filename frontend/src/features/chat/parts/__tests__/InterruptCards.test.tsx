/** The approval and input cards. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

const getMock = vi.fn();
const postMock = vi.fn();
const resumeMock = vi.fn().mockResolvedValue(undefined);
vi.mock('@/shared/api', () => ({
  api: { get: (...a: unknown[]) => getMock(...a), post: (...a: unknown[]) => postMock(...a) },
}));
vi.mock('@assistant-ui/react-ag-ui', () => ({ useAgUiSubmitInterruptResponses: () => resumeMock }));
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (_k: string, o?: Record<string, unknown>) =>
      String(o?.defaultValue ?? _k).replace(/\{\{(\w+)\}\}/g, (_m, n) => String(o?.[n] ?? '')),
  }),
}));

import { ApprovalCard, InputRequestCard } from '../InterruptCards';
import { fieldsFromSchema } from '../inputSchema';

const wrap = (ui: React.ReactNode) =>
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      {ui}
    </QueryClientProvider>
  );

const approval = {
  id: 'p1',
  type: 'media.approval',
  version: '1.0.0',
  payload: {
    interruptId: 'act-1',
    actionId: 'act-1',
    summary: 'Tag 3 assets',
    effectClass: 'write',
    resources: ['asset a-1'],
    url: '/interrupts/act-1',
    expiresAt: '2099-01-01T00:00:00Z',
  },
};

describe('ApprovalCard', () => {
  beforeEach(() => {
    getMock.mockReset().mockResolvedValue({ data: { id: 'act-1', status: 'pending' } });
    postMock.mockReset().mockResolvedValue({ data: {} });
    resumeMock.mockClear();
  });

  it('decides with a new key, then resumes with kind approval', async () => {
    wrap(<ApprovalCard part={approval} />);
    await userEvent.click(await screen.findByRole('button', { name: 'Approve' }));
    await waitFor(() => expect(resumeMock).toHaveBeenCalled());
    const [url, body, options] = postMock.mock.calls[0];
    expect(url).toBe('agents/actions/act-1/decision');
    expect(body).toEqual({ decision: 'approve' });
    expect(options.headers['Idempotency-Key']).toBeTruthy();
    expect(resumeMock).toHaveBeenCalledWith([
      { interruptId: 'act-1', status: 'resolved', payload: { kind: 'approval' } },
    ]);
  });

  it('approve is not a submit button (never the Enter default)', async () => {
    wrap(<ApprovalCard part={approval} />);
    expect(await screen.findByRole('button', { name: 'Approve' })).toHaveAttribute(
      'type',
      'button'
    );
  });

  it('says so when the caller cannot approve', async () => {
    postMock.mockRejectedValue(Object.assign(new Error('no'), { code: 'NOT_APPROVER' }));
    wrap(<ApprovalCard part={approval} />);
    await userEvent.click(await screen.findByRole('button', { name: 'Deny' }));
    expect(await screen.findByRole('alert')).toHaveTextContent("You can't approve this request.");
    expect(resumeMock).not.toHaveBeenCalled();
  });

  it('shows the decision once made', async () => {
    getMock.mockResolvedValue({ data: { id: 'act-1', status: 'rejected', decision: 'reject' } });
    wrap(<ApprovalCard part={approval} />);
    expect(await screen.findByText('Denied')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Approve' })).toBeNull();
  });
});

describe('InputRequestCard', () => {
  beforeEach(() => resumeMock.mockClear());

  it('never renders a field that asks for a secret', () => {
    const fields = fieldsFromSchema({
      properties: {
        name: { type: 'string' },
        password: { type: 'string' },
        pin: { type: 'string', format: 'password' },
        n: { type: 'integer' },
        ok: { type: 'boolean' },
        pick: { enum: ['a', 'b'] },
      },
    });
    expect(fields.map((f) => [f.name, f.type])).toEqual([
      ['name', 'string'],
      ['n', 'number'],
      ['ok', 'boolean'],
      ['pick', 'choice'],
    ]);
  });

  it('requires the required fields, then resumes with kind message', async () => {
    const part = {
      id: 'p2',
      type: 'media.input',
      version: '1.0.0',
      payload: {
        interruptId: 'int-1',
        message: 'Which collection?',
        url: '/x',
        expiresAt: '2099-01-01T00:00:00Z',
        responseSchema: {
          properties: { collection: { type: 'string', title: 'Collection' } },
          required: ['collection'],
        },
      },
    };
    wrap(<InputRequestCard part={part} />);
    await userEvent.click(screen.getByRole('button', { name: 'Send answer' }));
    expect(resumeMock).not.toHaveBeenCalled();
    await userEvent.type(screen.getByLabelText(/Collection/), 'Trailers');
    await userEvent.click(screen.getByRole('button', { name: 'Send answer' }));
    await waitFor(() =>
      expect(resumeMock).toHaveBeenCalledWith([
        {
          interruptId: 'int-1',
          status: 'resolved',
          payload: { kind: 'message', text: JSON.stringify({ collection: 'Trailers' }) },
        },
      ])
    );
  });

  it('says when the request expired', () => {
    const part = {
      id: 'p3',
      type: 'media.input',
      version: '1.0.0',
      payload: { interruptId: 'i', message: 'm', url: '/x', expiresAt: '2000-01-01T00:00:00Z' },
    };
    wrap(<InputRequestCard part={part} />);
    expect(screen.getByRole('status')).toHaveTextContent('This request expired.');
  });
});
