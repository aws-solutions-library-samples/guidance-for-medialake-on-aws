/**
 * Stop in the composer ends the stream AND cancels the run on the server (FE-10, WF-01
 * path D). The composer is the same in Console's chat panel and in the Agents Space.
 */
import { describe, it, expect, vi } from 'vitest';
import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Observable } from 'rxjs';
import { AbstractAgent, type BaseEvent, type RunAgentInput } from '@ag-ui/client';
import { useAgUiRuntime } from '@assistant-ui/react-ag-ui';
import { AssistantRuntimeProvider } from '@assistant-ui/react';

const stop = vi.hoisted(() => vi.fn(async () => undefined));
vi.mock('../turnController', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../turnController')>()),
  stopServerRun: stop,
}));
vi.mock('../../store', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../store')>()),
  useActiveSessionId: () => 's-1',
}));
vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (k: string, o?: { defaultValue?: string }) => o?.defaultValue ?? k }),
}));
vi.mock('../MarkdownText', () => ({ MarkdownText: () => null }));

import { AssistantThread } from '../AssistantThread';
import { ThreadQueryProvider } from './ThreadQueryProvider';

if (!('scrollTo' in Element.prototype)) {
  // @ts-expect-error test shim
  Element.prototype.scrollTo = () => {};
}

/** A run that starts and keeps going until it is aborted. */
class EndlessAgent extends AbstractAgent {
  run(input: RunAgentInput) {
    return new Observable<BaseEvent>((sub) => {
      sub.next({ type: 'RUN_STARTED', threadId: input.threadId, runId: 'r1' } as BaseEvent);
    }) as never;
  }
}

function Harness() {
  const runtime = useAgUiRuntime({ agent: new EndlessAgent() });
  return (
    <AssistantRuntimeProvider runtime={runtime}>
      <ThreadQueryProvider>
        <AssistantThread />
      </ThreadQueryProvider>
    </AssistantRuntimeProvider>
  );
}

describe('Stop in the composer', () => {
  it('cancels the open session run on the server, once, and the composer goes back to Send', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.type(screen.getByRole('textbox'), 'hello');
    await user.click(screen.getByRole('button', { name: 'Send message' }));
    const stopButton = await screen.findByRole('button', { name: 'Stop' });
    expect(stop).not.toHaveBeenCalled();
    await act(() => user.click(stopButton));
    expect(stop).toHaveBeenCalledTimes(1);
    expect(stop).toHaveBeenCalledWith('s-1');
    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Send message' })).toBeInTheDocument()
    );
  });
});
