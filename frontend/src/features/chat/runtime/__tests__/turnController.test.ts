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

const warn = vi.hoisted(() => vi.fn());
vi.mock('@/utils/logger', () => ({ logger: { warn, debug: vi.fn(), error: vi.fn() } }));

import {
  createTurnController,
  lastUserText,
  mintTraceparent,
  newRetryToken,
  onRunStopped,
  registerTurnController,
  stopServerRun,
} from '../turnController';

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
    warn.mockReset();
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

  describe('Stop cancels the run on the server (FE-10)', () => {
    const cancelCalls = () => urls().filter((u) => String(u).endsWith('/cancel'));
    const refused = (code: string) =>
      Promise.reject(Object.assign(new Error(code), { code, status: 409 }));

    it('Stop mid-run calls the run cancel route once, with its own idempotency key', async () => {
      postMock.mockResolvedValueOnce(started('run-1')).mockResolvedValueOnce({ data: {} });
      const c = createTurnController({ sessionId: 's-1' });
      await c.beginRun(input('hi'));
      await c.stop();
      expect(cancelCalls()).toEqual(['agents/runs/run-1/cancel']);
      const [, body, options] = postMock.mock.calls[1];
      expect(body).toEqual({});
      expect(options.headers['Idempotency-Key']).toMatch(/^[0-9a-f-]{36}$/);
      expect(options.headers['Idempotency-Key']).not.toBe(
        postMock.mock.calls[0][2].headers['Idempotency-Key']
      );
    });

    it('Stop before the run id is known cancels the run as soon as the start answers', async () => {
      let answer!: (v: unknown) => void;
      postMock
        .mockImplementationOnce(() => new Promise((r) => (answer = r)))
        .mockResolvedValueOnce({ data: {} });
      const c = createTurnController({ sessionId: 's-1' });
      const begun = c.beginRun(input('hi'));
      await vi.waitFor(() => expect(answer).toBeTypeOf('function'));
      await c.stop(); // the start call is still out
      expect(cancelCalls()).toEqual([]);
      answer(started('run-new'));
      await begun;
      expect(cancelCalls()).toEqual(['agents/runs/run-new/cancel']);
    });

    it('Stop before the run id is known never cancels the previous, ended run', async () => {
      let answer!: (v: unknown) => void;
      postMock
        .mockResolvedValueOnce(started('run-old'))
        .mockImplementationOnce(() => new Promise((r) => (answer = r)))
        .mockResolvedValueOnce({ data: {} });
      const c = createTurnController({ sessionId: 's-1' });
      await c.beginRun(input('first'));
      const begun = c.beginRun(input('second'));
      await vi.waitFor(() => expect(answer).toBeTypeOf('function'));
      await c.stop();
      answer(started('run-new'));
      await begun;
      expect(cancelCalls()).toEqual(['agents/runs/run-new/cancel']);
    });

    it('Stop, then a new send while the first start is still out: the first run is still cancelled', async () => {
      const answers: Array<(v: unknown) => void> = [];
      postMock.mockImplementation((url: string) =>
        url === 'agents/runs' ? new Promise((r) => answers.push(r)) : Promise.resolve({ data: {} })
      );
      const c = createTurnController({ sessionId: 's-1' });
      const first = c.beginRun(input('first'));
      await vi.waitFor(() => expect(answers).toHaveLength(1));
      await c.stop();
      const second = c.beginRun(input('second'));
      await vi.waitFor(() => expect(answers).toHaveLength(2));
      answers[0](started('run-1'));
      await first;
      expect(cancelCalls()).toEqual(['agents/runs/run-1/cancel']);
      answers[1](started('run-2'));
      await second;
      expect(cancelCalls()).toEqual(['agents/runs/run-1/cancel']); // the second was not stopped
      expect(c.state.runId).toBe('run-2');
    });

    it('an older start that answers after a newer one does not move the chat run back', async () => {
      const answers: Array<(v: unknown) => void> = [];
      postMock.mockImplementation((url: string) =>
        url === 'agents/runs' ? new Promise((r) => answers.push(r)) : Promise.resolve({ data: {} })
      );
      const c = createTurnController({ sessionId: 's-1' });
      const first = c.beginRun(input('first'));
      await vi.waitFor(() => expect(answers).toHaveLength(1));
      const second = c.beginRun(input('second'));
      await vi.waitFor(() => expect(answers).toHaveLength(2));
      answers[1](started('run-2'));
      await second;
      answers[0](started('run-1'));
      await first;
      expect(c.state.runId).toBe('run-2');
      await c.stop();
      expect(cancelCalls()).toEqual(['agents/runs/run-2/cancel']);
    });

    it('Stop during a resume (an approved card) cancels the resumed run once it answers', async () => {
      let answer!: (v: unknown) => void;
      postMock
        .mockResolvedValueOnce({
          data: { runId: 'run-9', status: 'awaiting-approval', approvalActionId: 'act-9' },
        })
        .mockImplementationOnce(() => new Promise((r) => (answer = r)))
        .mockResolvedValueOnce({ data: {} });
      const c = createTurnController({ sessionId: 's-1' });
      await c.beginRun(input('big job'));
      const abort = new AbortController();
      const resumed = c.beginRun(
        input('ok', {
          resume: [{ interruptId: 'act-9', status: 'approved', payload: { kind: 'approval' } }],
        }),
        abort.signal
      );
      await vi.waitFor(() => expect(answer).toBeTypeOf('function'));
      abort.abort(); // Stop aborts the stream; the resume call is not tied to it
      await c.stop();
      answer(started('run-9'));
      await resumed;
      expect(urls()).toEqual([
        'agents/runs',
        'agents/runs/run-9/input',
        'agents/runs/run-9/cancel',
      ]);
      expect(postMock.mock.calls[1][2].signal).toBeUndefined();
    });

    it('the start call is not aborted by the stream signal, so its run id is always learnt', async () => {
      postMock.mockResolvedValueOnce(started('run-1'));
      const c = createTurnController({ sessionId: 's-1' });
      const abort = new AbortController();
      abort.abort();
      await c.beginRun(input('hi'), abort.signal);
      expect(postMock.mock.calls[0][2].signal).toBeUndefined();
    });

    it('Stop after the run already ended: the 409 RUN_NOT_OPEN is quiet', async () => {
      postMock
        .mockResolvedValueOnce(started('run-1'))
        .mockImplementationOnce(() => refused('RUN_NOT_OPEN'));
      const c = createTurnController({ sessionId: 's-1' });
      await c.beginRun(input('hi'));
      await expect(c.stop()).resolves.toBeUndefined();
      expect(warn).not.toHaveBeenCalled();
    });

    it('a cancel that fails (network, 5xx) does not throw, is logged, and is not retried', async () => {
      postMock
        .mockResolvedValueOnce(started('run-1'))
        .mockImplementationOnce(() =>
          Promise.reject(Object.assign(new Error('boom'), { code: 'INTERNAL_ERROR', status: 500 }))
        );
      const c = createTurnController({ sessionId: 's-1' });
      await c.beginRun(input('hi'));
      await expect(c.stop()).resolves.toBeUndefined();
      expect(cancelCalls()).toHaveLength(1);
      expect(warn).toHaveBeenCalledTimes(1);
    });

    it('tells its listeners after the cancel has its answer (200, 409 or a failure), not before', async () => {
      const heard: string[] = [];
      const undo = onRunStopped((id) => heard.push(id));
      let answer!: (v: unknown) => void;
      postMock
        .mockResolvedValueOnce(started('run-1'))
        .mockImplementationOnce(() => new Promise((r) => (answer = r)))
        .mockImplementationOnce(() => refused('RUN_NOT_OPEN'))
        .mockImplementationOnce(() =>
          Promise.reject(Object.assign(new Error('boom'), { code: 'INTERNAL_ERROR', status: 500 }))
        );
      const c = createTurnController({ sessionId: 's-1' });
      await c.beginRun(input('hi'));
      const stopping = c.stop();
      await vi.waitFor(() => expect(answer).toBeTypeOf('function'));
      expect(heard).toEqual([]); // the cancel is still out
      answer({ data: {} });
      await stopping;
      expect(heard).toEqual(['s-1']);
      await c.stop();
      await c.stop();
      expect(heard).toEqual(['s-1', 's-1', 's-1']);
      undo();
      postMock.mockResolvedValueOnce({ data: {} });
      await c.stop();
      expect(heard).toHaveLength(3);
    });

    it('a listener that throws does not stop the next one, nor make Stop throw', async () => {
      const heard: string[] = [];
      const undoBad = onRunStopped(() => {
        throw new Error('bad listener');
      });
      const undoGood = onRunStopped((id) => heard.push(id));
      postMock.mockResolvedValueOnce(started('run-1')).mockResolvedValueOnce({ data: {} });
      const c = createTurnController({ sessionId: 's-1' });
      await c.beginRun(input('hi'));
      await expect(c.stop()).resolves.toBeUndefined();
      expect(heard).toEqual(['s-1']);
      undoBad();
      undoGood();
    });

    it('Stop with no run yet in this chat calls nothing', async () => {
      const c = createTurnController({ sessionId: 's-1' });
      await c.stop();
      expect(postMock).not.toHaveBeenCalled();
    });

    it('a new message on a paused run still cancels it once, then starts', async () => {
      postMock
        .mockResolvedValueOnce({
          data: { runId: 'run-9', status: 'awaiting-approval', approvalActionId: 'act-9' },
        })
        .mockResolvedValueOnce({ data: {} })
        .mockResolvedValueOnce(started('run-10'));
      const c = createTurnController({ sessionId: 's-1' });
      await c.beginRun(input('big job'));
      await c.beginRun(input('something else'));
      expect(urls()).toEqual(['agents/runs', 'agents/runs/run-9/cancel', 'agents/runs']);
    });

    it('stopServerRun reaches the registered controller of that session only', async () => {
      postMock.mockResolvedValue(started('run-a'));
      const a = createTurnController({ sessionId: 's-a' });
      const b = createTurnController({ sessionId: 's-b' });
      const undoA = registerTurnController('s-a', a);
      const undoB = registerTurnController('s-b', b);
      await a.beginRun(input('a'));
      postMock.mockResolvedValue({ data: {} });
      await stopServerRun('s-a');
      await stopServerRun('s-b'); // no run in b: nothing
      await stopServerRun(null);
      expect(cancelCalls()).toEqual(['agents/runs/run-a/cancel']);
      undoA();
      undoB();
      await stopServerRun('s-a'); // released: nothing more
      expect(cancelCalls()).toHaveLength(1);
    });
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

  it('starts a Retry as a continuation once per token; a later run with that token is not one', async () => {
    postMock.mockResolvedValue(started('run-3'));
    const c = createTurnController({ sessionId: 's-1' });
    const retry = { forwardedProps: { runConfig: { mlRetry: newRetryToken() } } };
    await c.beginRun(input('find it', retry));
    expect(postMock.mock.calls[0][1]).toEqual({ sessionId: 's-1', continuation: true });
    // The runtime keeps the last run config: a new question after it carries the same token.
    await c.beginRun(
      input('and the audio?', {
        ...retry,
        messages: [
          { id: 'm1', role: 'user', content: 'find it' },
          { id: 'a1', role: 'assistant', content: 'harbour.mp4' },
          { id: 'm2', role: 'user', content: 'and the audio?' },
        ],
      })
    );
    expect(postMock.mock.calls[1][1].input.parts[0].payload.text).toBe('and the audio?');
    expect(postMock.mock.calls[1][1].continuation).toBeUndefined();
  });

  it('a token this page never made, or one a new controller sees again, is no Retry', async () => {
    postMock.mockResolvedValue(started('run-5'));
    await createTurnController({ sessionId: 's-1' }).beginRun(
      input('made up', { forwardedProps: { runConfig: { mlRetry: 'not-made-here' } } })
    );
    expect(postMock.mock.calls[0][1].input.parts[0].payload.text).toBe('made up');
    const token = newRetryToken();
    const retry = { forwardedProps: { runConfig: { mlRetry: token } } };
    await createTurnController({ sessionId: 's-1' }).beginRun(input('find it', retry));
    expect(postMock.mock.calls[1][1].continuation).toBe(true);
    // The runtime keeps the run config; a controller made afresh must not take it as a Retry.
    await createTurnController({ sessionId: 's-1' }).beginRun(input('next question', retry));
    expect(postMock.mock.calls[2][1].input.parts[0].payload.text).toBe('next question');
  });

  it('a token on an input that does not end on a question is no Retry', async () => {
    postMock.mockResolvedValue(started('run-4'));
    const c = createTurnController({ sessionId: 's-1' });
    await c.beginRun(
      input('x', {
        forwardedProps: { runConfig: { mlRetry: newRetryToken() } },
        messages: [
          { id: 'm1', role: 'user', content: 'x' },
          { id: 'a1', role: 'assistant', content: 'y' },
        ],
      })
    );
    expect(postMock.mock.calls[0][1].input.parts[0].payload.text).toBe('x');
  });
});
