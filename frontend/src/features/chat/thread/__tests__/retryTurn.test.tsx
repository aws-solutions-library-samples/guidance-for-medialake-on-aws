/**
 * Retry answers the turn's question again. The run it starts carries the thread up to and
 * including that question (no reply steps after it, nothing blank), and the turn controller
 * starts it as a continuation: the question is already in the session's history, so the
 * start adds no second copy of it. Every Retry is the same: on a reply with a tool step, on
 * a reply with none, from the failed-answer row, after a stopped turn, and twice in a row.
 */
import { useEffect, useRef, useState } from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Subject } from 'rxjs';
import { AbstractAgent, type BaseEvent, type RunAgentInput } from '@ag-ui/client';
import { useAgUiRuntime } from '@assistant-ui/react-ag-ui';
import { AssistantRuntimeProvider } from '@assistant-ui/react';

const postMock = vi.hoisted(() => vi.fn());
vi.mock('@/shared/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/shared/api')>()),
  api: { post: (...a: unknown[]) => postMock(...a), get: vi.fn() },
}));
vi.mock('../../api/sessionsClient', () => ({
  ensureServerSession: vi.fn().mockResolvedValue(undefined),
}));
vi.mock('../../store', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../store')>()),
  useActiveSessionId: () => 's-1',
}));
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, o?: Record<string, unknown>) =>
      String(o?.defaultValue ?? key).replace(/\{\{(\w+)\}\}/g, (_m, name) => String(o?.[name])),
  }),
}));
vi.mock('../../runtime/MarkdownText', () => ({
  MarkdownText: ({ text }: { text?: string }) => <p>{text}</p>,
}));

import { AssistantThread } from '../../runtime/AssistantThread';
import { ThreadQueryProvider } from '../../runtime/__tests__/ThreadQueryProvider';
import { createTurnController } from '../../runtime/turnController';

if (!('scrollTo' in Element.prototype)) {
  // @ts-expect-error test shim
  Element.prototype.scrollTo = () => {};
}

/** An agent that records each run's input and lets the test script each run's events. */
class ScriptedAgent extends AbstractAgent {
  readonly inputs: RunAgentInput[] = [];
  private runs: Subject<BaseEvent>[] = [];
  run(input: RunAgentInput) {
    this.inputs.push(input);
    const events = new Subject<BaseEvent>();
    this.runs.push(events);
    return events.asObservable() as never;
  }
  get current() {
    return this.runs[this.runs.length - 1];
  }
}

let runtimeRef: ReturnType<typeof useAgUiRuntime> | null = null;

function Harness({ agent }: { agent: ScriptedAgent }) {
  const runtime = useAgUiRuntime({ agent });
  const sent = useRef(false);
  useEffect(() => {
    runtimeRef = runtime;
  }, [runtime]);
  useEffect(() => {
    if (sent.current) return;
    sent.current = true;
    runtime.thread.append?.({ role: 'user', content: [{ type: 'text', text: 'find the video' }] });
  }, [runtime]);
  return (
    <AssistantRuntimeProvider runtime={runtime}>
      <ThreadQueryProvider>
        <AssistantThread />
      </ThreadQueryProvider>
    </AssistantRuntimeProvider>
  );
}

function setup() {
  const agent = new ScriptedAgent();
  function Root() {
    const [a] = useState(() => agent);
    return <Harness agent={a} />;
  }
  render(<Root />);
  const emit = async (...events: Record<string, unknown>[]) => {
    for (const event of events) {
      await act(async () => {
        agent.current.next(event as BaseEvent);
      });
    }
  };
  const end = () =>
    act(async () => {
      agent.current.complete();
    });
  return { agent, emit, end };
}

let n = 0;
const reply = (text: string) => {
  n += 1;
  return [
    { type: 'TEXT_MESSAGE_START', messageId: `text-${n}`, role: 'assistant' },
    { type: 'TEXT_MESSAGE_CONTENT', messageId: `text-${n}`, delta: text },
    { type: 'TEXT_MESSAGE_END', messageId: `text-${n}` },
  ];
};
/** A backend tool step: its call, then its result (the runtime ran it). */
const toolStep = () => {
  n += 1;
  return [
    {
      type: 'TOOL_CALL_START',
      toolCallId: `call-${n}`,
      toolCallName: 'search_assets',
      parentMessageId: `step-${n}`,
    },
    { type: 'TOOL_CALL_ARGS', toolCallId: `call-${n}`, delta: '{"q":"video"}' },
    { type: 'TOOL_CALL_END', toolCallId: `call-${n}` },
    {
      type: 'TOOL_CALL_RESULT',
      messageId: `result-${n}`,
      toolCallId: `call-${n}`,
      content: '3 assets',
      role: 'tool',
    },
  ];
};
const started = (runId: string) => ({ type: 'RUN_STARTED', threadId: 's-1', runId });
const finished = (runId: string) => ({ type: 'RUN_FINISHED', threadId: 's-1', runId });

const textOf = (message: unknown): string => {
  const content = (message as { content?: unknown }).content;
  if (typeof content === 'string') return content;
  if (Array.isArray(content))
    return content.map((p) => String((p as { text?: unknown }).text ?? '')).join('');
  return '';
};

/** What a Retry's run must look like, here and on the wire. */
async function expectRetryRun(input: RunAgentInput) {
  const last = input.messages[input.messages.length - 1];
  expect(last.role).toBe('user');
  expect(textOf(last)).toBe('find the video');
  expect(input.messages.filter((m) => m.role === 'user')).toHaveLength(1);
  for (const m of input.messages) {
    if (m.role === 'user' || (m.role === 'assistant' && !('toolCalls' in m && m.toolCalls))) {
      expect(textOf(m).trim()).not.toBe('');
    }
  }
  postMock.mockClear();
  postMock.mockResolvedValue({ data: { runId: 'run-x', status: 'running' } });
  await controller.beginRun(input);
  const [url, body] = postMock.mock.calls[0];
  expect(url).toBe('agents/runs');
  expect(body).toEqual({ sessionId: 's-1', continuation: true });
}

let controller: ReturnType<typeof createTurnController>;
beforeEach(() => {
  n = 0;
  runtimeRef = null;
  postMock.mockReset().mockResolvedValue({ data: { runId: 'run-1', status: 'running' } });
  controller = createTurnController({ sessionId: 's-1' });
});

const retryButton = () => {
  const all = screen.getAllByRole('button', { name: 'Retry' });
  return all[all.length - 1];
};

describe('Retry answers the question again, as a continuation', () => {
  it('on a reply with a tool step', async () => {
    const { agent, emit, end } = setup();
    await waitFor(() => expect(agent.inputs).toHaveLength(1));
    // The first start is the question itself: it is sent once, as input.
    await controller.beginRun(agent.inputs[0]);
    expect(postMock.mock.calls[0][1].input.parts[0].payload.text).toBe('find the video');
    await emit(started('r1'), ...toolStep(), ...reply('It is harbour.mp4'), finished('r1'));
    await end();
    await userEvent.click(await screen.findByRole('button', { name: 'Retry' }));
    await waitFor(() => expect(agent.inputs).toHaveLength(2));
    await expectRetryRun(agent.inputs[1]);
  });

  it('on a reply with no tool step', async () => {
    const { agent, emit, end } = setup();
    await waitFor(() => expect(agent.inputs).toHaveLength(1));
    await controller.beginRun(agent.inputs[0]);
    await emit(started('r1'), ...reply('It is harbour.mp4'), finished('r1'));
    await end();
    await userEvent.click(await screen.findByRole('button', { name: 'Retry' }));
    await waitFor(() => expect(agent.inputs).toHaveLength(2));
    await expectRetryRun(agent.inputs[1]);
  });

  it('from the failed-answer row', async () => {
    const { agent, emit, end } = setup();
    await waitFor(() => expect(agent.inputs).toHaveLength(1));
    await controller.beginRun(agent.inputs[0]);
    await emit(started('r1'), ...toolStep(), { type: 'RUN_ERROR', message: 'model overloaded' });
    await end();
    const row = await screen.findByRole('alert');
    await userEvent.click(row.querySelector('button')!);
    await waitFor(() => expect(agent.inputs).toHaveLength(2));
    await expectRetryRun(agent.inputs[1]);
  });

  it('after a stopped turn', async () => {
    const { agent, emit } = setup();
    await waitFor(() => expect(agent.inputs).toHaveLength(1));
    await controller.beginRun(agent.inputs[0]);
    await emit(started('r1'), ...toolStep(), ...reply('Looking'));
    await act(async () => {
      runtimeRef!.thread.cancelRun();
    });
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Stop' })).toBeNull());
    await userEvent.click(retryButton());
    await waitFor(() => expect(agent.inputs).toHaveLength(2));
    await expectRetryRun(agent.inputs[1]);
  });

  it('twice in a row', async () => {
    const { agent, emit, end } = setup();
    await waitFor(() => expect(agent.inputs).toHaveLength(1));
    await controller.beginRun(agent.inputs[0]);
    await emit(started('r1'), ...toolStep(), ...reply('First'), finished('r1'));
    await end();
    await userEvent.click(await screen.findByRole('button', { name: 'Retry' }));
    await waitFor(() => expect(agent.inputs).toHaveLength(2));
    await expectRetryRun(agent.inputs[1]);
    await emit(started('r2'), ...toolStep(), ...reply('Second'), finished('r2'));
    await end();
    await userEvent.click(retryButton());
    await waitFor(() => expect(agent.inputs).toHaveLength(3));
    await expectRetryRun(agent.inputs[2]);
  });
});
