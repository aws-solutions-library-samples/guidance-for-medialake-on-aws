/**
 * MediaLakeAgUiAgent — the AG-UI transport for the Agent Fabric chat runtime.
 *
 * Still the only file in the chat feature that calls `fetch` (FE "The AG-UI
 * transport"). Subclasses `@ag-ui/client`'s `HttpAgent` and, once per AG-UI
 * request:
 *
 * 1. calls the injected `beginRun`, which starts, resumes or cancels the Fabric
 *    run through the `api` client, and opens the stream the answer's
 *    `stream` descriptor names: never a URL from build config;
 * 2. authenticates with a FRESH Cognito access token, and copies it into
 *    `forwardedProps.userAccessToken` for the runtime's context fetch;
 * 3. retries the transient 409 `SESSION_BUSY` a few times with jittered backoff;
 * 4. parses the SSE events and reports `RUN_FINISHED` to the turn controller,
 *    which records the outcome and any open interrupt. No regex cancels an
 *    interrupt any more;
 * 5. answers a high-cost start (202, no stream) with a short local
 *    event stream whose approval card resumes like any other.
 */
import { HttpAgent, type HttpAgentConfig } from '@ag-ui/client';
import type { RunAgentInput } from '@ag-ui/core';
import type { RunFinishedOutcome, RunStart, RunStreamDescriptor } from './turnController';

import { coalesceAssistantTurnStream } from './coalesceAssistantTurn';

/** AgentCore runtime session id header name. */
export const AGENTCORE_SESSION_HEADER = 'X-Amzn-Bedrock-AgentCore-Runtime-Session-Id';

/**
 * A run POST that lands while AgentCore is provisioning or tearing down the
 * runtime session comes back 409 (`SESSION_BUSY`). AG-UI clients do not
 * auto-retry it, so this one does, briefly: it delays a real user's turn.
 */
const SESSION_BUSY_STATUS = 409;
const SESSION_BUSY_MAX_ATTEMPTS = 4;
const SESSION_BUSY_BASE_DELAY_MS = 250;

function sessionBusyDelay(attempt: number): number {
  const exponential = SESSION_BUSY_BASE_DELAY_MS * 2 ** attempt;
  return exponential + Math.random() * SESSION_BUSY_BASE_DELAY_MS;
}

/** The runtime invocations URL for a stream descriptor (RunStart.stream). */
export function streamUrl(stream: RunStreamDescriptor): string {
  const url = new URL(stream.runtimeUrl);
  url.searchParams.set('qualifier', stream.qualifier);
  return url.toString();
}

export interface MediaLakeAgUiAgentConfig extends Omit<
  HttpAgentConfig,
  'headers' | 'fetch' | 'url'
> {
  /** Returns a valid Cognito access token used as the Bearer credential. */
  getAccessToken: () => Promise<string>;
  /** The context payload sent as `forwardedProps` on every run. */
  getForwardedProps?: (threadId?: string) => Record<string, unknown>;
  /** Starts, resumes or cancels the Fabric run through the api client, never fetch. */
  beginRun: (input: RunAgentInput, signal?: AbortSignal) => Promise<RunStart>;
  onRunFinished?: (runId: string, outcome: RunFinishedOutcome) => void;
  /** Loads the approval part for a high-cost start (GET /agents/actions/{id}). */
  loadApproval?: (actionId: string) => Promise<Record<string, unknown>>;
}

/** Parse SSE `data:` events from a byte stream and report RUN_FINISHED. */
export function observeRunFinished(
  response: Response,
  runId: string,
  onRunFinished?: (runId: string, outcome: RunFinishedOutcome) => void
): Response {
  if (!response.body || !onRunFinished) return response;
  const decoder = new TextDecoder();
  let buffer = '';
  const report = (block: string) => {
    for (const line of block.split('\n')) {
      if (!line.startsWith('data:')) continue;
      try {
        const event = JSON.parse(line.slice(5).trim()) as {
          type?: string;
          outcome?: { type?: string; interrupts?: Array<{ id?: string }> };
        };
        if (event.type !== 'RUN_FINISHED') continue;
        const interruptId = event.outcome?.interrupts?.[0]?.id;
        onRunFinished(runId, {
          type: event.outcome?.type === 'interrupt' ? 'interrupt' : 'success',
          interruptId,
        });
      } catch {
        /* a non-JSON data line is not ours to judge */
      }
    }
  };
  const watcher = new TransformStream<Uint8Array, Uint8Array>({
    transform(chunk, controller) {
      try {
        buffer += decoder.decode(chunk, { stream: true });
        const blocks = buffer.split('\n\n');
        buffer = blocks.pop() ?? '';
        blocks.forEach(report);
      } catch {
        /* observation must never break the stream */
      }
      controller.enqueue(chunk);
    },
    flush() {
      if (buffer) report(buffer);
    },
  });
  return new Response(response.body.pipeThrough(watcher), {
    status: response.status,
    statusText: response.statusText,
    headers: response.headers,
  });
}

/** A local SSE answer for a high-cost run awaiting approval. */
export function awaitingApprovalStream(
  input: RunAgentInput,
  start: RunStart,
  approvalPart: Record<string, unknown>
): Response {
  const events = [
    { type: 'RUN_STARTED', threadId: input.threadId, runId: start.runId },
    { type: 'CUSTOM', name: 'ml.part', value: approvalPart },
    {
      type: 'RUN_FINISHED',
      threadId: input.threadId,
      runId: start.runId,
      outcome: {
        type: 'interrupt',
        interrupts: [{ id: start.approvalActionId, reason: 'approval' }],
      },
    },
  ];
  const body = events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join('');
  return new Response(body, { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
}

export class MediaLakeAgUiAgent extends HttpAgent {
  constructor({
    getAccessToken,
    getForwardedProps,
    beginRun,
    onRunFinished,
    loadApproval,
    ...cfg
  }: MediaLakeAgUiAgentConfig) {
    super({
      ...cfg,
      // The real URL comes from RunStart.stream; this placeholder is never fetched.
      url: 'about:blank',
      fetch: async (_url, init) => {
        let input: RunAgentInput;
        try {
          input = JSON.parse(String(init.body)) as RunAgentInput;
        } catch {
          return new Response('Invalid run input', { status: 400 });
        }

        const start = await beginRun(input, init.signal ?? undefined);
        if (!start.stream) {
          if (start.status === 'awaiting-approval' && start.approvalActionId) {
            const part = (await loadApproval?.(start.approvalActionId)) ?? {
              type: 'media.approval',
              payload: { actionId: start.approvalActionId },
            };
            onRunFinished?.(start.runId, {
              type: 'interrupt',
              interruptId: start.approvalActionId,
            });
            return awaitingApprovalStream(input, start, part);
          }
          // A cancelled start (a rejected high-cost approval) streams nothing.
          return new Response(null, { status: 204 });
        }

        const token = await getAccessToken();
        const headers = new Headers(init.headers);
        headers.set('Authorization', `Bearer ${token}`);
        headers.set('Content-Type', 'application/json');
        headers.set('Accept', 'text/event-stream');
        headers.set('traceparent', start.traceparent);
        if (input.threadId) headers.set(AGENTCORE_SESSION_HEADER, input.threadId);

        const body = JSON.stringify({
          ...input,
          runId: start.runId,
          forwardedProps: {
            ...(getForwardedProps?.(input.threadId) ?? {}),
            ...((input as { forwardedProps?: Record<string, unknown> }).forwardedProps ?? {}),
            userAccessToken: token,
          },
        });
        const url = streamUrl(start.stream);

        let lastResponse: Response | undefined;
        for (let attempt = 0; attempt < SESSION_BUSY_MAX_ATTEMPTS; attempt += 1) {
          const response = await fetch(url, { ...init, body, headers });
          if (response.status !== SESSION_BUSY_STATUS) {
            // One assistant turn stays one message (ag-ui-strands names it twice
            // when the model writes text then calls a tool; main 9aca273f9). A
            // fresh coalescer per response, so ids merge only within a run.
            return observeRunFinished(
              coalesceAssistantTurnStream(response),
              start.runId,
              onRunFinished
            );
          }
          lastResponse = response;
          if (attempt === SESSION_BUSY_MAX_ATTEMPTS - 1) break;
          void response.body?.cancel().catch(() => undefined);
          if (init.signal?.aborted) break;
          await new Promise((resolve) => setTimeout(resolve, sessionBusyDelay(attempt)));
        }
        return lastResponse as Response;
      },
    });
  }
}
