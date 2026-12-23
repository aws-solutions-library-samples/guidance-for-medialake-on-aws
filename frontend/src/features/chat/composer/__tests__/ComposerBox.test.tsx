/**
 * The one composer box: controlled, no runtime. Placeholder, Enter and Shift+Enter, send
 * turning into Stop, the Esc order (mention list first, then stop), the blocked state, the
 * + button and the 1 to 8 line growth.
 */
import { useState } from 'react';
import { describe, it, expect, vi, afterEach } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

import { confirmToolAction, resetToolConfirms } from '../../runtime/toolConfirm';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, o?: { defaultValue?: string }) => o?.defaultValue ?? key,
  }),
}));

import { ComposerBox, type ComposerBoxProps } from '../ComposerBox';

const client = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false } } });

function Harness(props: Partial<ComposerBoxProps> & { initial?: string }) {
  const [value, setValue] = useState(props.initial ?? '');
  return (
    <QueryClientProvider client={client}>
      <ComposerBox
        value={value}
        onValueChange={setValue}
        send={props.send ?? vi.fn()}
        {...props}
        toolbar={props.toolbar ?? <button type="button">Model</button>}
      />
    </QueryClientProvider>
  );
}

afterEach(() => vi.restoreAllMocks());

describe('ComposerBox', () => {
  it('says # in the placeholder, not @', () => {
    render(<Harness />);
    const placeholder = screen.getByRole('textbox').getAttribute('placeholder') ?? '';
    expect(placeholder).toContain('#');
    expect(placeholder).not.toContain('@');
  });

  it('sends the trimmed text on Enter and keeps a new line on Shift+Enter', async () => {
    const send = vi.fn();
    const user = userEvent.setup();
    render(<Harness send={send} />);
    const box = screen.getByRole('textbox');
    await user.type(box, '  hello{Shift>}{Enter}{/Shift}there  ');
    expect(send).not.toHaveBeenCalled();
    expect((box as HTMLTextAreaElement).value).toBe('  hello\nthere  ');
    await user.keyboard('{Enter}');
    expect(send).toHaveBeenCalledTimes(1);
    expect(send).toHaveBeenCalledWith('hello\nthere', []);
  });

  it('puts the host toolbar in the bottom row, beside the send button', () => {
    render(<Harness />);
    expect(screen.getByRole('button', { name: 'Model' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Send message' })).toBeDisabled();
  });

  it('turns send into Stop while a reply runs, and Stop calls onStop', async () => {
    const onStop = vi.fn();
    render(<Harness running onStop={onStop} />);
    expect(screen.queryByRole('button', { name: 'Send message' })).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: 'Stop' }));
    expect(onStop).toHaveBeenCalledTimes(1);
  });

  it('Esc closes the mention list first, then stops the running reply', async () => {
    const onStop = vi.fn();
    const user = userEvent.setup();
    render(<Harness running onStop={onStop} />);
    await user.type(screen.getByRole('textbox'), '#');
    await user.keyboard('{Escape}');
    expect(onStop).not.toHaveBeenCalled();
    await user.keyboard('{Escape}');
    expect(onStop).toHaveBeenCalledTimes(1);
  });

  it('Esc does nothing when no reply runs', async () => {
    const onStop = vi.fn();
    const user = userEvent.setup();
    render(<Harness onStop={onStop} />);
    await user.type(screen.getByRole('textbox'), 'hi{Escape}');
    expect(onStop).not.toHaveBeenCalled();
  });

  it('is disabled with the reason shown when no model is allowed', () => {
    render(<Harness blockedReason="No model is available. Ask an admin." />);
    expect(screen.getByRole('textbox')).toBeDisabled();
    expect(screen.getByRole('status').textContent).toContain('Ask an admin');
    expect(screen.getByRole('button', { name: 'Mention an asset or collection' })).toBeDisabled();
  });

  it('the + button adds a # at the end, after a space when there is text', async () => {
    const user = userEvent.setup();
    render(<Harness initial="find" />);
    await user.click(screen.getByRole('button', { name: 'Mention an asset or collection' }));
    expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe('find #');
  });

  it('does not send on the Enter that confirms an IME candidate', () => {
    const send = vi.fn();
    render(<Harness send={send} initial="にほん" />);
    fireEvent.keyDown(screen.getByRole('textbox'), {
      key: 'Enter',
      isComposing: true,
      keyCode: 229,
    });
    expect(send).not.toHaveBeenCalled();
  });

  it('Esc stops the reply and declines a waiting save/deploy/run card, like the Stop button', async () => {
    let answer: boolean | undefined;
    void confirmToolAction({
      toolCallId: 't1',
      kind: 'run',
      title: 'Run it',
      details: [],
      approveLabel: 'Go',
    }).then((a) => {
      answer = a;
    });
    const onStop = vi.fn();
    const user = userEvent.setup();
    render(<Harness running onStop={onStop} />);
    await user.type(screen.getByRole('textbox'), 'x');
    await user.keyboard('{Escape}');
    await Promise.resolve();
    expect(onStop).toHaveBeenCalledTimes(1);
    expect(answer).toBe(false);
    resetToolConfirms();
  });

  it('a dismissed mention list opens again once the text is edited', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    const box = screen.getByRole('textbox');
    await user.type(box, '#');
    expect(document.querySelector('.absolute.bottom-full')).not.toBeNull();
    await user.keyboard('{Escape}');
    expect(document.querySelector('.absolute.bottom-full')).toBeNull();
    await user.type(box, 'a');
    await user.keyboard('{Backspace}');
    expect(document.querySelector('.absolute.bottom-full')).not.toBeNull();
  });

  it('grows with its text up to eight lines, then scrolls', async () => {
    const scrollHeight = vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get');
    scrollHeight.mockReturnValue(30);
    const user = userEvent.setup();
    render(<Harness />);
    const box = screen.getByRole('textbox') as HTMLTextAreaElement;
    await user.type(box, 'a');
    expect(box.style.height).toBe('30px');
    scrollHeight.mockReturnValue(900);
    await user.type(box, 'b');
    expect(box.style.height).toBe('192px');
  });
});
