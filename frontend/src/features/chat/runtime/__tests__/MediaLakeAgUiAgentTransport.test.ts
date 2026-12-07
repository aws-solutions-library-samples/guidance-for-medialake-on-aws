/**
 * The transport opens the stream RunStart names, carries the fresh
 * token and the traceparent, reports RUN_FINISHED by parsing SSE (no regex
 * interrupt cancel), and answers a high-cost start with a local
 * approval stream.
 */
import { describe, it, expect, vi, afterEach } from 'vitest';
import type { RunAgentInput } from '@ag-ui/core';
import {
  MediaLakeAgUiAgent,
  awaitingApprovalStream,
  observeRunFinished,
  streamUrl,
} from '../MediaLakeAgUiAgent';
import type { RunStart } from '../turnController';

type FetchInit = { body?: string; headers?: Record<string, string>; signal?: AbortSignal };

function agentFetch(agent: MediaLakeAgUiAgent) {
  return (
    (agent as unknown as { config?: { fetch?: typeof fetch }; fetch?: typeof fetch }).config
      ?.fetch ?? (agent as unknown as { fetch: typeof fetch }).fetch
  );
}

const TRACE = '00-0123456789abcdef0123456789abcdef-0123456789abcdef-01';
const running: RunStart = {
  runId: 'run-1',
  status: 'running',
  stream: {
    runtimeUrl: 'https://bedrock-agentcore.us-east-1.amazonaws.com/runtimes/arn%3Ax/invocations',
    qualifier: 'live',
  },
  traceparent: TRACE,
};
const body = JSON.stringify({ threadId: 'sess-1', runId: 'agui', messages: [], resume: undefined });

const sse = (events: unknown[]) =>
  new Response(events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join(''), { status: 200 });

async function drain(response: Response): Promise<string> {
  return await response.text();
}

describe('MediaLakeAgUiAgent transport', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('builds the stream URL with the qualifier', () => {
    expect(streamUrl(running.stream!)).toBe(
      'https://bedrock-agentcore.us-east-1.amazonaws.com/runtimes/arn%3Ax/invocations?qualifier=live'
    );
  });

  it('streams from RunStart with the token, traceparent and runId', async () => {
    const spy = vi.fn().mockResolvedValue(sse([{ type: 'RUN_STARTED' }]));
    vi.stubGlobal('fetch', spy);
    const agent = new MediaLakeAgUiAgent({
      threadId: 'sess-1',
      getAccessToken: async () => 'fresh-token',
      beginRun: async () => running,
    });

    await agentFetch(agent)!('about:blank', { body, headers: {} } as FetchInit);

    const [url, init] = spy.mock.calls[0];
    expect(url).toBe(streamUrl(running.stream!));
    const headers = init.headers as Headers;
    expect(headers.get('Authorization')).toBe('Bearer fresh-token');
    expect(headers.get('traceparent')).toBe(TRACE);
    const sent = JSON.parse(init.body);
    expect(sent.runId).toBe('run-1');
    expect(sent.forwardedProps.userAccessToken).toBe('fresh-token');
    // No interrupt is cancelled behind the user's back.
    expect(sent.resume).toBeUndefined();
  });

  it('reports RUN_FINISHED with its interrupt, leaving the bytes unchanged', async () => {
    const events = [
      { type: 'RUN_STARTED' },
      { type: 'RUN_FINISHED', outcome: { type: 'interrupt', interrupts: [{ id: 'act-1' }] } },
    ];
    const original = events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join('');
    const seen: unknown[] = [];
    const response = observeRunFinished(new Response(original), 'run-1', (...a) => seen.push(a));

    expect(await drain(response)).toBe(original);
    expect(seen).toEqual([['run-1', { type: 'interrupt', interruptId: 'act-1' }]]);
  });

  it('answers a high-cost start with a local approval stream', async () => {
    const spy = vi.fn();
    vi.stubGlobal('fetch', spy);
    const finished: unknown[] = [];
    const agent = new MediaLakeAgUiAgent({
      threadId: 'sess-1',
      getAccessToken: async () => 't',
      beginRun: async () => ({
        runId: 'run-9',
        status: 'awaiting-approval',
        approvalActionId: 'act-9',
        traceparent: TRACE,
      }),
      loadApproval: async (id) => ({ type: 'media.approval', payload: { actionId: id } }),
      onRunFinished: (...a) => finished.push(a),
    });

    const response = await agentFetch(agent)!('about:blank', { body, headers: {} } as FetchInit);
    const text = await drain(response);

    expect(spy).not.toHaveBeenCalled();
    expect(text).toContain('"type":"RUN_STARTED"');
    expect(text).toContain('"name":"ml.part"');
    expect(text).toContain('"id":"act-9"');
    expect(finished).toEqual([['run-9', { type: 'interrupt', interruptId: 'act-9' }]]);
  });

  it('builds the approval stream events in order', async () => {
    const input = { threadId: 's', runId: 'x' } as unknown as RunAgentInput;
    const response = awaitingApprovalStream(
      input,
      {
        runId: 'run-9',
        status: 'awaiting-approval',
        approvalActionId: 'act-9',
        traceparent: TRACE,
      },
      { type: 'media.approval', payload: {} }
    );
    const types = (await drain(response))
      .split('\n\n')
      .filter(Boolean)
      .map((b) => JSON.parse(b.slice(5)).type);
    expect(types).toEqual(['RUN_STARTED', 'CUSTOM', 'RUN_FINISHED']);
  });

  it('a rejected high-cost start streams nothing', async () => {
    const agent = new MediaLakeAgUiAgent({
      threadId: 'sess-1',
      getAccessToken: async () => 't',
      beginRun: async () => ({ runId: 'run-9', status: 'cancelled', traceparent: TRACE }),
    });
    const response = await agentFetch(agent)!('about:blank', { body, headers: {} } as FetchInit);
    expect(response.status).toBe(204);
  });
});
