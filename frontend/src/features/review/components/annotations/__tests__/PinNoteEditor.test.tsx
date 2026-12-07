/**
 * PinNoteEditor — the note editor that opens next to a new pin.
 *
 * It takes focus, saves on a debounce with a visible "Saved", and closes on Escape or
 * Done. Keystrokes stay inside it so annotation tool shortcuts do not fire while typing.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { createElement, type ReactNode } from 'react';
import { render, screen, waitFor, act } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

vi.mock('@/shared/api/apiClient', () => ({
  api: { get: vi.fn(), post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}));

import { api } from '@/shared/api/apiClient';
import { PinNoteEditor } from '../PinNoteEditor';
import type { Annotation } from '../../../types/review';

let queryClient: QueryClient;
const wrapper = ({ children }: { children: ReactNode }) =>
  createElement(QueryClientProvider, { client: queryClient }, children);

const pin: Annotation = {
  annotationId: 'ann-1',
  reviewId: 'rev-1',
  tenantId: 't-1',
  commentType: 'REGION',
  author: { id: 'me' },
  body: '',
  status: 'OPEN',
  revisionCycle: 0,
  extent: { kind: 'region', box: { x: 0.5, y: 0.5, width: 0.02, height: 0.02 } },
};

const renderEditor = (onClose = vi.fn()) => {
  render(
    <PinNoteEditor
      reviewId="rev-1"
      annotation={pin}
      anchor={{ left: 100, top: 100, width: 10, height: 10 }}
      bounds={{ width: 1000, height: 600 }}
      onClose={onClose}
    />,
    { wrapper }
  );
  return onClose;
};

beforeEach(() => {
  vi.clearAllMocks();
  queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
});
afterEach(() => vi.useRealTimers());

describe('PinNoteEditor', () => {
  it('opens next to the pin with focus in the note field', () => {
    renderEditor();
    const dialog = screen.getByRole('dialog', { name: 'Note editor' });
    expect(dialog).toHaveStyle({ left: '118px', top: '100px' });
    expect(screen.getByRole('textbox', { name: 'Note text' })).toHaveFocus();
  });

  it('saves after typing and says Saved', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    vi.mocked(api.put).mockResolvedValue({ data: { ...pin, body: 'Too dark' } });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    renderEditor();
    await user.type(screen.getByRole('textbox', { name: 'Note text' }), 'Too dark');
    expect(screen.getByTestId('note-save-status')).toHaveTextContent('Saving…');
    await act(async () => {
      vi.advanceTimersByTime(900);
    });
    await waitFor(() => expect(api.put).toHaveBeenCalledTimes(1));
    expect(api.put).toHaveBeenCalledWith('reviews/rev-1/annotations/ann-1', { body: 'Too dark' });
    await waitFor(() => expect(screen.getByTestId('note-save-status')).toHaveTextContent('Saved'));
  });

  it('closes on Escape and on Done', async () => {
    const onClose = renderEditor();
    await userEvent.keyboard('{Escape}');
    expect(onClose).toHaveBeenCalledTimes(1);
    await userEvent.click(screen.getByRole('button', { name: 'Done' }));
    expect(onClose).toHaveBeenCalledTimes(2);
  });

  it('flips to the left of the pin near the right edge', () => {
    render(
      <PinNoteEditor
        reviewId="rev-1"
        annotation={pin}
        anchor={{ left: 900, top: 50, width: 10, height: 10 }}
        bounds={{ width: 1000, height: 600 }}
        onClose={vi.fn()}
      />,
      { wrapper }
    );
    expect(screen.getByRole('dialog', { name: 'Note editor' })).toHaveStyle({ left: '612px' });
  });
});
