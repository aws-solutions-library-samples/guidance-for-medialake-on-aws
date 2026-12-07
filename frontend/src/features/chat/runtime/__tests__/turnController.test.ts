/**
 * The turn controller picks the Fabric call for each AG-UI request (FE "The
 * AG-UI transport"): start, cancel-then-start while paused, resume with
 * a decision and run input, and the refused-model resend. It mints a
 * W3C traceparent per turn.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import type { RunAgentInput } from '@ag-ui/core';

const postMock = vi.fn();
vi.mock('@/shared/api', () => ({ api: { post: (...a: unknown[]) => postMock(...a) } }));
vi.mock('../../api/sessionsClient', () => ({
  ensureServerSession: vi.fn().mockResolvedValue(undefined),
}));

import { createTurnController, lastUserText, mintTraceparent } from '../turnController';

const input = (text: string, extra: Record<string, unknown> = {}): RunAgentInput =>
  ({
    threadId: 's-1',
    runId: 'agui-run',
    messages: [{ id: 'm1', role: 'user', content: text }],
    tools: [],
    context: [],
    state: {},
    forwardedProps: {},
    ...extra,
  }) as unknown as RunAgentInput;

const started = (runId: string, extra: Record<string, unknown> = {}) => ({
  data: {
    runId,
    status: 'running',
    stream: { runtimeUrl: 'https://rt.example/x', qualifier: 'live' },
    ...extra,
  },
});

const urls = () => postMock.mock.calls.map((c) => c[0]);

describe('turnController', () => {
  beforeEach(() => {
    postMock.mockReset();
  });

  it('mints a W3C traceparent', () => {
    expect(mintTraceparent()).toMatch(/^00-[0-9a-f]{32}-[0-9a-f]{16}-01$/);
  });

  it('reads the last user message', () => {
    expect(lastUserText(input('hello'))).toBe('hello');
  });

  it('starts a run with a full text part, an idempotency key and the traceparent', async () => {
    postMock.mockResolvedValue(started('run-1'));
    const c = createTurnController({ sessionId: 's-1' });
    const start = await c.beginRun(input('hi'));

    expect(start.runId).toBe('run-1');
    const [url, body, options] = postMock.mock.calls[0];
    expect(url).toBe('agents/runs');
    expect(body.sessionId).toBe('s-1');
    expect(body.input.parts[0]).toMatchObject({
      type: 'text',
      version: '1.0.0',
      payload: { text: 'hi' },
    });
    expect(body.input.parts[0].id).toBeTruthy();
    expect(options.headers['Idempotency-Key']).toBeTruthy();
    expect(options.headers.traceparent).toBe(start.traceparent);
  });

  it('cancels a paused run before starting the next', async () => {
    postMock.mockResolvedValueOnce(started('run-1'));
    const c = createTurnController({ sessionId: 's-1' });
    await c.beginRun(input('first'));
    c.onRunFinished('run-1', { type: 'interrupt', interruptId: 'act-1' });

    postMock.mockResolvedValueOnce({ data: {} }).mockResolvedValueOnce(started('run-2'));
    await c.beginRun(input('second'));

    expect(urls()).toEqual(['agents/runs', 'agents/runs/run-1/cancel', 'agents/runs']);
    expect(c.state.runId).toBe('run-2');
  });

  it('resumes an approval: decision, then run input', async () => {
    postMock.mockResolvedValueOnce(started('run-1'));
    const c = createTurnController({ sessionId: 's-1' });
    await c.beginRun(input('do it'));
    c.onRunFinished('run-1', { type: 'interrupt', interruptId: 'act-1' });

    postMock.mockResolvedValueOnce({ data: {} }).mockResolvedValueOnce(started('run-1'));
    await c.beginRun(input('do it', { resume: [{ interruptId: 'act-1', status: 'approved' }] }));

    expect(urls().slice(1)).toEqual(['agents/actions/act-1/decision', 'agents/runs/run-1/input']);
    expect(postMock.mock.calls[1][1]).toEqual({ decision: 'approve' });
    expect(postMock.mock.calls[2][1]).toEqual({ kind: 'approval', interruptId: 'act-1' });
  });

  it('still resumes when the card already decided (409)', async () => {
    postMock.mockResolvedValueOnce(started('run-1'));
    const c = createTurnController({ sessionId: 's-1' });
    await c.beginRun(input('do it'));

    postMock
      .mockRejectedValueOnce(Object.assign(new Error('conflict'), { code: 'CONFLICT' }))
      .mockResolvedValueOnce(started('run-1'));
    await c.beginRun(input('do it', { resume: [{ interruptId: 'act-1', status: 'rejected' }] }));
    expect(urls()[urls().length - 1]).toBe('agents/runs/run-1/input');
  });

  it('resends once without a refused model', async () => {
    postMock
      .mockRejectedValueOnce(Object.assign(new Error('no'), { code: 'MODEL_NOT_ALLOWED' }))
      .mockResolvedValueOnce(started('run-1'));
    const c = createTurnController({ sessionId: 's-1', getModelProfileId: () => 'opus-5-5' });
    await c.beginRun(input('hi'));

    expect(postMock.mock.calls[0][1].modelProfileId).toBe('opus-5-5');
    expect(postMock.mock.calls[1][1].modelProfileId).toBeUndefined();
  });

  it('surfaces any other start error', async () => {
    postMock.mockImplementation(() =>
      Promise.reject(Object.assign(new Error('nope'), { code: 'FORBIDDEN' }))
    );
    const c = createTurnController({ sessionId: 's-1' });
    const caught = await c.beginRun(input('hi')).then(
      () => undefined,
      (e: unknown) => e
    );
    expect((caught as { code?: string }).code).toBe('FORBIDDEN');
    expect(postMock).toHaveBeenCalledTimes(1);
  });

  it('records a high-cost start as paused on its approval', async () => {
    postMock.mockResolvedValue({
      data: { runId: 'run-9', status: 'awaiting-approval', approvalActionId: 'act-9' },
    });
    const c = createTurnController({ sessionId: 's-1' });
    await c.beginRun(input('big job'));
    expect(c.state).toEqual({ runId: 'run-9', openInterruptId: 'act-9' });
  });

  it('continues, rather than repeating the user, when the input ends on a tool result', async () => {
    // The open canvas answered a frontend tool; assistant-ui starts the next run itself.
    postMock.mockResolvedValue(started('run-2'));
    const c = createTurnController({ sessionId: 's-1' });
    await c.beginRun(
      input('build it', {
        messages: [
          { id: 'm1', role: 'user', content: 'build it' },
          { id: 'a1', role: 'assistant', toolCalls: [{ id: 'tc1' }] },
          { id: 't1', role: 'tool', toolCallId: 'tc1', content: '{"ok":true}' },
        ],
      })
    );
    const [url, body] = postMock.mock.calls[0];
    expect(url).toBe('agents/runs');
    expect(body).toMatchObject({ sessionId: 's-1', continuation: true });
    expect(body.input).toBeUndefined();
  });
});
