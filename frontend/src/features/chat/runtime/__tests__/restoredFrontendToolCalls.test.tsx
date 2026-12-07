/**
 * A reopened chat replays its frontend tool calls as history; it never runs them again.
 *
 * A turn that built a pipeline parks on `canvas_apply_edits`, the browser applies the
 * edits, and the continuation that would have stored the result stalls. The stored
 * transcript then holds the call without its result. Reopening the chat must show that
 * call, not apply the same edits to the canvas a second time (every node reappeared as
 * a "(2)" copy) and start a continuation run from the second result.
 */
import { describe, it, expect, vi } from 'vitest';
import { render, waitFor } from '@testing-library/react';
import { useEffect } from 'react';
import { EMPTY } from 'rxjs';
import { AbstractAgent, type RunAgentInput } from '@ag-ui/client';
import { useAgUiRuntime } from '@assistant-ui/react-ag-ui';
import { AssistantRuntimeProvider } from '@assistant-ui/react';

const loadAgUiHistory = vi.fn();
vi.mock('../../api/sessionsClient', () => ({
  loadAgUiHistory: (...a: unknown[]) => loadAgUiHistory(...a),
}));
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), error: vi.fn(), warn: vi.fn(), info: vi.fn() },
}));

import { loadSessionHistory, RESTORED_TOOL_RESULT } from '../sessionHistory';
import { FrontendTools } from '../FrontendToolsHost';
import { useFrontendToolRegistry } from '../frontendToolRegistry';

const EDITS = { edits: [{ op: 'add_node', ref: 'a', nodeId: 'ingest' }] };

const STALLED_TURN = [
  { id: 's:1', role: 'user', content: 'Build me an ingest pipeline' },
  {
    id: 's:2',
    role: 'assistant',
    toolCalls: [
      {
        id: 'call-applied',
        type: 'function',
        function: { name: 'canvas_apply_edits', arguments: JSON.stringify(EDITS) },
      },
    ],
  },
];

class IdleAgent extends AbstractAgent {
  runs = 0;
  run(_input: RunAgentInput) {
    void _input;
    this.runs += 1;
    return EMPTY as never;
  }
}

type Runtime = ReturnType<typeof useAgUiRuntime>;

function ReopenedChat({
  agent,
  onRuntime,
}: {
  agent: IdleAgent;
  onRuntime: (runtime: Runtime) => void;
}) {
  const runtime = useAgUiRuntime({
    agent,
    adapters: {
      history: {
        load: () => loadSessionHistory('s'),
        async append() {},
      },
    },
  });
  useEffect(() => onRuntime(runtime), [onRuntime, runtime]);
  return (
    <AssistantRuntimeProvider runtime={runtime}>
      <FrontendTools />
    </AssistantRuntimeProvider>
  );
}

describe('restored frontend tool calls', () => {
  it('does not apply restored canvas edits again when the chat is reopened', async () => {
    loadAgUiHistory.mockResolvedValue(STALLED_TURN);
    const applyEdits = vi.fn(async () => ({ ok: true }));
    const unregister = useFrontendToolRegistry
      .getState()
      .register({ canvas_apply_edits: applyEdits });
    const agent = new IdleAgent();
    let runtime: Runtime | undefined;
    const onRuntime = (r: Runtime) => {
      runtime = r;
    };
    try {
      render(<ReopenedChat agent={agent} onRuntime={onRuntime} />);
      await waitFor(() =>
        expect(runtime?.thread.getState().messages.length ?? 0).toBeGreaterThanOrEqual(2)
      );
      // Let any tool execution and continuation the runtime schedules settle.
      await new Promise((resolve) => setTimeout(resolve, 50));
      expect(applyEdits).not.toHaveBeenCalled();
      expect(agent.runs).toBe(0);
    } finally {
      unregister();
    }
  });

  it('replays a call without a stored result as settled history', async () => {
    loadAgUiHistory.mockResolvedValue(STALLED_TURN);
    const repository = await loadSessionHistory('s');
    const assistant = repository.messages.find((m) => m.message.id === 's:2')?.message;
    expect(assistant?.content).toEqual([
      expect.objectContaining({
        type: 'tool-call',
        toolCallId: 'call-applied',
        result: RESTORED_TOOL_RESULT,
      }),
    ]);
  });

  it('keeps the stored result of a call that has one', async () => {
    loadAgUiHistory.mockResolvedValue([
      ...STALLED_TURN,
      { id: 's:2-tool-0', role: 'tool', toolCallId: 'call-applied', content: '{"ok":true}' },
    ]);
    const repository = await loadSessionHistory('s');
    const assistant = repository.messages.find((m) => m.message.id === 's:2')?.message;
    expect(assistant?.content).toEqual([
      expect.objectContaining({
        type: 'tool-call',
        toolCallId: 'call-applied',
        result: { ok: true },
      }),
    ]);
  });
});
