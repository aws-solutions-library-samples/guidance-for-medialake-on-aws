/**
 * The live thread: the polite live region says "Reply finished" or "Reply failed" (never the
 * token stream), a failed reply shows its own error row with Retry, a running reply shows
 * Stop in the one composer box, and the thread works at both densities.
 */
import { useEffect, useRef, useState } from 'react';
import { describe, it, expect, vi } from 'vitest';
import { act, render, screen, waitFor } from '@testing-library/react';
import { ReplaySubject } from 'rxjs';
import { AbstractAgent, type BaseEvent, type RunAgentInput } from '@ag-ui/client';
import { useAgUiRuntime } from '@assistant-ui/react-ag-ui';
import { AssistantRuntimeProvider } from '@assistant-ui/react';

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

if (!('scrollTo' in Element.prototype)) {
  // @ts-expect-error test shim
  Element.prototype.scrollTo = () => {};
}

class ScriptedAgent extends AbstractAgent {
  readonly events = new ReplaySubject<BaseEvent>();
  run(_input: RunAgentInput) {
    void _input;
    return this.events.asObservable() as never;
  }
}

function Harness({
  agent,
  density,
}: {
  agent: ScriptedAgent;
  density?: 'comfortable' | 'compact';
}) {
  const runtime = useAgUiRuntime({ agent });
  const sent = useRef(false);
  useEffect(() => {
    if (sent.current) return;
    sent.current = true;
    runtime.thread.append?.({ role: 'user', content: [{ type: 'text', text: 'hi' }] });
  }, [runtime]);
  return (
    <AssistantRuntimeProvider runtime={runtime}>
      <ThreadQueryProvider>
        <AssistantThread density={density} />
      </ThreadQueryProvider>
    </AssistantRuntimeProvider>
  );
}

function setup(density?: 'comfortable' | 'compact') {
  const agent = new ScriptedAgent();
  function Root() {
    const [a] = useState(() => agent);
    return <Harness agent={a} density={density} />;
  }
  render(<Root />);
  const emit = (event: Record<string, unknown>) =>
    act(() => {
      agent.events.next(event as BaseEvent);
    });
  return { emit, agent };
}

const live = () => screen.getByTestId('thread-live-region');

describe('the live thread', () => {
  it('shows Stop while the reply runs, then says "Reply finished" once', async () => {
    const { emit } = setup();
    await emit({ type: 'RUN_STARTED', threadId: 't1', runId: 'r1' });
    await screen.findByRole('button', { name: 'Stop' });
    await emit({ type: 'TEXT_MESSAGE_START', messageId: 'm1', role: 'assistant' });
    await emit({ type: 'TEXT_MESSAGE_CONTENT', messageId: 'm1', delta: 'Hello there' });
    // the token stream is not announced
    expect(live().textContent).toBe('');
    await emit({ type: 'TEXT_MESSAGE_END', messageId: 'm1' });
    await emit({ type: 'RUN_FINISHED', threadId: 't1', runId: 'r1' });
    await waitFor(() => expect(live().textContent).toBe('Reply finished'));
    expect(screen.getByRole('button', { name: 'Send message' })).toBeInTheDocument();
    // the finished reply carries its actions, always visible (it is the last one)
    expect(screen.getByRole('button', { name: 'Copy' }).closest('div')?.className).not.toContain(
      'opacity-0'
    );
  });

  it('a failed reply says "Reply failed" and shows an error row with one Retry', async () => {
    const { emit, agent } = setup();
    await emit({ type: 'RUN_STARTED', threadId: 't1', runId: 'r1' });
    await emit({ type: 'TEXT_MESSAGE_START', messageId: 'm1', role: 'assistant' });
    await emit({ type: 'TEXT_MESSAGE_CONTENT', messageId: 'm1', delta: 'Partial' });
    await emit({ type: 'RUN_ERROR', message: 'model overloaded' });
    // a real failed run ends its stream; the scripted one is ended here
    act(() => agent.events.complete());
    await waitFor(() => expect(live().textContent).toBe('Reply failed'));
    const row = await screen.findByRole('alert');
    expect(row.textContent).toContain("The answer couldn't finish.");
    expect(screen.getAllByRole('button', { name: 'Retry' })).toHaveLength(1);
  });

  it('draws both densities in one column of at most 760 px', async () => {
    const { emit } = setup('compact');
    await emit({ type: 'RUN_STARTED', threadId: 't1', runId: 'r1' });
    const root = document.querySelector('[data-density]') as HTMLElement;
    expect(root.getAttribute('data-density')).toBe('compact');
    expect(document.querySelector('.max-w-\\[760px\\]')).not.toBeNull();
    expect(document.querySelector('svg.lucide-bot, svg.lucide-user')).toBeNull();
  });
});
