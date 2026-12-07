/**
 * The AG-UI protocol contract states that a 409 from AgentCore
 * (`RetryableConflictException` → `SESSION_BUSY`) is transient and that AG-UI
 * clients do NOT auto-retry it — the caller must. A run POST that lands while a
 * runtime session is being provisioned or torn down would otherwise fail the
 * user's turn outright.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { MediaLakeAgUiAgent } from '../MediaLakeAgUiAgent';

/** Minimal init shape the fetch override reads (avoids the DOM global in lint). */
type FetchInit = { body?: string; headers?: Record<string, string>; signal?: AbortSignal };

/** Reach the fetch override the agent handed to HttpAgent. */
function agentFetch(agent: MediaLakeAgUiAgent) {
  return (
    (agent as unknown as { config?: { fetch?: typeof fetch }; fetch?: typeof fetch }).config
      ?.fetch ?? (agent as unknown as { fetch: typeof fetch }).fetch
  );
}

function makeAgent() {
  return new MediaLakeAgUiAgent({
    threadId: 'sess-1',
    getAccessToken: async () => 'token',
    getForwardedProps: () => ({}),
    beginRun: async () => ({
      runId: 'run-1',
      status: 'running',
      stream: { runtimeUrl: 'https://example.invalid/invocations', qualifier: 'live' },
      traceparent: '00-0123456789abcdef0123456789abcdef-0123456789abcdef-01',
    }),
  });
}

const okResponse = () => new Response('ok', { status: 200 });
const busyResponse = () => new Response('busy', { status: 409 });

describe('MediaLakeAgUiAgent — transient SESSION_BUSY retry', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it('passes a successful response straight through', async () => {
    const spy = vi.fn().mockResolvedValue(okResponse());
    vi.stubGlobal('fetch', spy);
    const doFetch = agentFetch(makeAgent());

    const res = await doFetch!('https://example.invalid/invocations', {
      body: '{"threadId":"sess-1"}',
      headers: {},
    } as FetchInit);

    expect(res.status).toBe(200);
    expect(spy).toHaveBeenCalledTimes(1);
  });

  it('retries a 409 and returns the eventual success', async () => {
    const spy = vi
      .fn()
      .mockResolvedValueOnce(busyResponse())
      .mockResolvedValueOnce(busyResponse())
      .mockResolvedValue(okResponse());
    vi.stubGlobal('fetch', spy);
    const doFetch = agentFetch(makeAgent());

    const promise = doFetch!('https://example.invalid/invocations', {
      body: '{"threadId":"sess-1"}',
      headers: {},
    } as FetchInit);
    await vi.runAllTimersAsync();
    const res = await promise;

    expect(res.status).toBe(200);
    expect(spy).toHaveBeenCalledTimes(3);
  });

  it('gives up after a bounded number of attempts and returns the last 409', async () => {
    const spy = vi.fn().mockResolvedValue(busyResponse());
    vi.stubGlobal('fetch', spy);
    const doFetch = agentFetch(makeAgent());

    const promise = doFetch!('https://example.invalid/invocations', {
      body: '{"threadId":"sess-1"}',
      headers: {},
    } as FetchInit);
    await vi.runAllTimersAsync();
    const res = await promise;

    expect(res.status).toBe(409);
    expect(spy).toHaveBeenCalledTimes(4);
  });

  it('does NOT retry a non-409 failure', async () => {
    const spy = vi.fn().mockResolvedValue(new Response('denied', { status: 403 }));
    vi.stubGlobal('fetch', spy);
    const doFetch = agentFetch(makeAgent());

    const res = await doFetch!('https://example.invalid/invocations', {
      body: '{"threadId":"sess-1"}',
      headers: {},
    } as FetchInit);

    expect(res.status).toBe(403);
    expect(spy).toHaveBeenCalledTimes(1);
  });

  it('stops retrying once the run is aborted', async () => {
    const spy = vi.fn().mockResolvedValue(busyResponse());
    vi.stubGlobal('fetch', spy);
    const doFetch = agentFetch(makeAgent());
    const controller = new AbortController();
    controller.abort();

    const promise = doFetch!('https://example.invalid/invocations', {
      body: '{"threadId":"sess-1"}',
      headers: {},
      signal: controller.signal,
    } as FetchInit);
    await vi.runAllTimersAsync();
    const res = await promise;

    expect(res.status).toBe(409);
    expect(spy).toHaveBeenCalledTimes(1);
  });
});
