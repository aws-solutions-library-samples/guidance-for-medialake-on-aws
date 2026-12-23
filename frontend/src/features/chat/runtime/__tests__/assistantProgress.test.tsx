/**
 * The assistant bubble is never blank while a run is working.
 *
 * The AG-UI runtime inserts an empty assistant placeholder at RUN_STARTED, and
 * TEXT_MESSAGE_START / reasoning starts add parts with no text yet. Until the
 * first text delta the bubble had nothing to render, so a reply that spent a
 * minute on tools or thinking showed as an empty bubble. The run here is driven
 * event by event so each intermediate state can be checked.
 */
import { useEffect, useRef, useState } from 'react';
import { describe, it, expect, vi } from 'vitest';
import { act, render, screen, waitFor } from '@testing-library/react';
import { ReplaySubject } from 'rxjs';
import { AbstractAgent, type BaseEvent, type RunAgentInput } from '@ag-ui/client';
import { useAgUiRuntime } from '@assistant-ui/react-ag-ui';
import { AssistantRuntimeProvider } from '@assistant-ui/react';

if (!('scrollTo' in Element.prototype)) {
  // @ts-expect-error test shim
  Element.prototype.scrollTo = () => {};
}

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (_k: string, o?: { defaultValue?: string }) => o?.defaultValue ?? _k }),
}));
vi.mock('../ChatAssetCard', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../ChatAssetCard')>()),
  ChatAssetCard: () => null,
}));

import { AssistantThread } from '../AssistantThread';
import { ThreadQueryProvider } from './ThreadQueryProvider';

const THINKING = 'Thinking...';

class ScriptedAgent extends AbstractAgent {
  readonly events = new ReplaySubject<BaseEvent>();
  run(_input: RunAgentInput) {
    void _input;
    return this.events.asObservable() as never;
  }
}

function Harness({ agent }: { agent: ScriptedAgent }) {
  const runtime = useAgUiRuntime({ agent, showThinking: true });
  const sent = useRef(false);
  useEffect(() => {
    if (sent.current) return;
    sent.current = true;
    runtime.thread.append?.({ role: 'user', content: [{ type: 'text', text: 'hi' }] });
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
  const emit = (event: Record<string, unknown>) =>
    act(() => {
      agent.events.next(event as BaseEvent);
    });
  return { emit, agent };
}

const indicator = () => screen.queryByText(THINKING);

describe('assistant progress while the reply has no text yet', () => {
  it('shows a thinking indicator from run start until the first text delta', async () => {
    const { emit } = setup();
    await emit({ type: 'RUN_STARTED', threadId: 't1', runId: 'r1' });
    await waitFor(() => expect(indicator()).not.toBeNull());

    // A text message opened with no delta yet is still nothing to read.
    await emit({ type: 'TEXT_MESSAGE_START', messageId: 'm1', role: 'assistant' });
    expect(indicator()).not.toBeNull();

    await emit({ type: 'TEXT_MESSAGE_CONTENT', messageId: 'm1', delta: 'Hello there' });
    await waitFor(() => expect(screen.getByText('Hello there')).toBeInTheDocument());
    expect(indicator()).toBeNull();
  });

  it('keeps the indicator through empty reasoning and after a tool result', async () => {
    const { emit } = setup();
    await emit({ type: 'RUN_STARTED', threadId: 't1', runId: 'r1' });
    await emit({ type: 'REASONING_START', messageId: 'r-1' });
    await emit({ type: 'REASONING_MESSAGE_START', messageId: 'r-1', role: 'reasoning' });
    await waitFor(() => expect(indicator()).not.toBeNull());

    // A running tool's own card names the step; no second indicator under it.
    await emit({ type: 'TOOL_CALL_START', toolCallId: 'c1', toolCallName: 'search_assets' });
    await waitFor(() => expect(screen.getByText('Running')).toBeInTheDocument());
    expect(indicator()).toBeNull();

    // The tool finished and the model is thinking again: progress is visible.
    await emit({ type: 'TOOL_CALL_END', toolCallId: 'c1' });
    await emit({
      type: 'TOOL_CALL_RESULT',
      toolCallId: 'c1',
      messageId: 'tool-1',
      content: '{"ok":true}',
    });
    await waitFor(() => expect(indicator()).not.toBeNull());

    await emit({ type: 'RUN_FINISHED', threadId: 't1', runId: 'r1' });
    await waitFor(() => expect(indicator()).toBeNull());
  });
});
