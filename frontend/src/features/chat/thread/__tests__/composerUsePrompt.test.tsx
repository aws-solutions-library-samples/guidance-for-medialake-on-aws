/**
 * "Use a prompt" in the thread that renders (`AssistantThread` -> `ThreadComposer` ->
 * `ComposerBox`): the book button and `/prompt` + Enter open the dialog, and the dialog's
 * directive is sent as the user's next message. `/prompt` itself is never sent.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { of } from 'rxjs';
import { AbstractAgent, type RunAgentInput } from '@ag-ui/client';
import { useAgUiRuntime } from '@assistant-ui/react-ag-ui';
import { AssistantRuntimeProvider } from '@assistant-ui/react';
import { AssistantThread } from '../../runtime/AssistantThread';
import { ThreadQueryProvider } from '../../runtime/__tests__/ThreadQueryProvider';

if (!('scrollTo' in Element.prototype)) {
  // @ts-expect-error test shim
  Element.prototype.scrollTo = () => {};
}
vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (k: string, o?: { defaultValue?: string }) => o?.defaultValue ?? k }),
}));
vi.mock('../../runtime/MarkdownText', () => ({ MarkdownText: () => null }));
// The dialog itself is the prompt catalog; here only its open/send contract matters.
vi.mock('../../composer/UsePromptDialog', () => ({
  UsePromptDialog: (props: {
    initialQuery?: string;
    onClose: () => void;
    onSend: (text: string) => void;
  }) => (
    <div role="dialog" aria-label="use a prompt">
      <span data-testid="prompt-query">{props.initialQuery}</span>
      <button type="button" onClick={() => props.onSend('Use the prompt `shots` (version 1)')}>
        send directive
      </button>
      <button type="button" onClick={props.onClose}>
        close
      </button>
    </div>
  ),
}));

const runs = vi.hoisted(() => ({ inputs: [] as RunAgentInput[] }));

class RecordingAgent extends AbstractAgent {
  run(input: RunAgentInput) {
    runs.inputs.push(input);
    return of() as never;
  }
}

function Harness({ blocked }: { blocked?: string }) {
  const runtime = useAgUiRuntime({ agent: new RecordingAgent() });
  return (
    <AssistantRuntimeProvider runtime={runtime}>
      <ThreadQueryProvider>
        <AssistantThread composerBlockedReason={blocked} />
      </ThreadQueryProvider>
    </AssistantRuntimeProvider>
  );
}

function userTexts(): string[] {
  return runs.inputs.flatMap((input) =>
    input.messages
      .filter((m) => m.role === 'user')
      .map((m) => (typeof m.content === 'string' ? m.content : JSON.stringify(m.content)))
  );
}

beforeEach(() => {
  runs.inputs = [];
});

describe('Use a prompt in the thread composer', () => {
  it('the book button opens the dialog, and its directive is sent as the next message', async () => {
    render(<Harness />);
    expect(screen.queryByRole('dialog')).toBeNull();
    await userEvent.click(screen.getByTestId('composer-use-prompt'));
    expect(screen.getByRole('dialog')).toBeTruthy();
    expect(screen.getByTestId('prompt-query').textContent).toBe('');
    await userEvent.click(screen.getByRole('button', { name: 'send directive' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    await waitFor(() => expect(userTexts().join('\n')).toContain('Use the prompt `shots`'));
  });

  it('/prompt with words and Enter opens the dialog with those words, and sends nothing', async () => {
    render(<Harness />);
    const box = screen.getByRole('textbox');
    await userEvent.type(box, '/prompt shot window{Enter}');
    expect(screen.getByTestId('prompt-query').textContent).toBe('shot window');
    expect((box as HTMLTextAreaElement).value).toBe('');
    expect(runs.inputs).toEqual([]);
  });

  it('closing the dialog sends nothing', async () => {
    render(<Harness />);
    await userEvent.click(screen.getByTestId('composer-use-prompt'));
    await userEvent.click(screen.getByRole('button', { name: 'close' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(runs.inputs).toEqual([]);
  });

  it('other text still sends on Enter', async () => {
    render(<Harness />);
    await userEvent.type(screen.getByRole('textbox'), 'hello{Enter}');
    await waitFor(() => expect(userTexts()).toContain('hello'));
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('the button is disabled when no model is allowed', () => {
    render(<Harness blocked="No model is available. Ask an admin." />);
    expect(screen.getByTestId('composer-use-prompt')).toHaveProperty('disabled', true);
  });
});
