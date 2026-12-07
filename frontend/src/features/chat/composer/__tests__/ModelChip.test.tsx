/**
 * The model chip's "applies from your next message" note describes a pending
 * change. Once the next message starts on the new model the change has happened,
 * so the note goes away. A switch made while an answer is still streaming
 * applies to the message after that answer, so its note stays until that one starts.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

let running = false;
vi.mock('@assistant-ui/react', () => ({
  useAuiState: (select: (s: { thread: { isRunning: boolean } }) => unknown) =>
    select({ thread: { isRunning: running } }),
}));
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (_k: string, o?: Record<string, unknown>) =>
      String(o?.defaultValue ?? _k).replace(/\{\{(\w+)\}\}/g, (_m, n) => String(o?.[n] ?? '')),
  }),
}));
vi.mock('@/shared/components/ui/primitives', () => ({
  Button: ({ children, ...rest }: { children: React.ReactNode }) => (
    <button type="button" {...rest}>
      {children}
    </button>
  ),
  Checkbox: () => null,
  Popover: ({
    trigger,
    children,
  }: {
    trigger: React.ReactNode;
    children: (a: { close: () => void }) => React.ReactNode;
  }) => (
    <div>
      {trigger}
      {children({ close: () => {} })}
    </div>
  ),
}));

const OPTIONS = {
  models: [
    { modelProfileId: 'sonnet', displayName: 'Sonnet' },
    { modelProfileId: 'haiku', displayName: 'Haiku' },
  ],
  defaultModelProfileId: 'sonnet',
};
vi.mock('../useChatOptions', () => ({
  useChatOptions: () => ({ data: OPTIONS }),
  useSessionModel: () => ({ data: null }),
  useSetModel: () => ({
    mutate: (_v: unknown, cb: { onSuccess: () => void }) => cb.onSuccess(),
  }),
}));

import { ModelChip } from '../ModelChip';

const NOTE = /next message/i;

describe('ModelChip note', () => {
  beforeEach(() => {
    running = false;
  });

  it('goes away when the next message starts', async () => {
    const { rerender } = render(<ModelChip sessionId="s1" />);
    await userEvent.click(screen.getByRole('option', { name: /Haiku/ }));
    expect(screen.getByRole('status')).toHaveTextContent(NOTE);

    running = true;
    act(() => rerender(<ModelChip sessionId="s1" />));
    expect(screen.queryByRole('status')).toBeNull();

    running = false;
    act(() => rerender(<ModelChip sessionId="s1" />));
    expect(screen.queryByRole('status')).toBeNull();
    expect(screen.getByRole('button', { name: /Model: Haiku/ })).toBeInTheDocument();
  });

  it('stays through the answer that was streaming when the switch was made', async () => {
    running = true;
    const { rerender } = render(<ModelChip sessionId="s1" />);
    await userEvent.click(screen.getByRole('option', { name: /Haiku/ }));
    expect(screen.getByRole('status')).toHaveTextContent(NOTE);

    running = false;
    act(() => rerender(<ModelChip sessionId="s1" />));
    expect(screen.getByRole('status')).toHaveTextContent(NOTE);

    running = true;
    act(() => rerender(<ModelChip sessionId="s1" />));
    expect(screen.queryByRole('status')).toBeNull();
  });
});
