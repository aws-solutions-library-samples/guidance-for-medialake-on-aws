/**
 * Clear All with undo.
 *
 * Clear All used to delete every notification the moment it was pressed, with no
 * way back. It now hides them, offers Undo, and deletes only when the undo window
 * closes — bounded to the newest notification the user saw, so arrivals during
 * the window survive.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, act, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';

const toastInfo = vi.fn();
const toastDismiss = vi.fn();
const toastError = vi.fn();
vi.mock('@/shared/toast', () => ({
  toast: Object.assign(vi.fn(), {
    info: (...args: unknown[]) => toastInfo(...args),
    dismiss: (...args: unknown[]) => toastDismiss(...args),
    error: (...args: unknown[]) => toastError(...args),
  }),
}));

const dismissAll = vi.fn();
vi.mock('../client', () => ({
  notificationApi: { dismissAll: (...args: unknown[]) => dismissAll(...args) },
}));

import { useClearAllWithUndo, CLEAR_ALL_UNDO_MS } from '../mutations';
import { usePendingClear } from '../../store';
import type { Notification } from '../../types';

const labels = { cleared: (n: number) => `Cleared ${n}`, undo: 'Undo' };

function notification(id: string, timestamp: string, read = false): Notification {
  return {
    notificationId: id,
    type: 'comment_mention',
    title: id,
    body: '',
    read,
    priority: 'normal',
    createdAt: timestamp,
    timestamp,
  } as Notification;
}

const ITEMS = [
  notification('older', '2026-01-01T00:00:00Z', true),
  notification('newest', '2026-01-01T00:00:09Z'),
  notification('middle', '2026-01-01T00:00:05Z'),
];

function setup() {
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  return renderHook(() => ({ clearAll: useClearAllWithUndo(labels), pending: usePendingClear() }), {
    wrapper,
  });
}

/** The options the hook passed to the Undo toast. */
const toastOptions = () =>
  toastInfo.mock.calls[toastInfo.mock.calls.length - 1][1] as {
    duration: number;
    action: { label: string; onClick: () => void };
    onClose: () => void;
  };

describe('useClearAllWithUndo', () => {
  beforeEach(() => {
    toastInfo.mockReset();
    toastDismiss.mockReset();
    toastError.mockReset();
    dismissAll.mockReset().mockResolvedValue({ success: true, dismissed: 3 });
  });

  it('hides the notifications and offers Undo without deleting anything yet', () => {
    const { result } = setup();
    act(() => result.current.clearAll.clear(ITEMS));

    expect(result.current.pending).toEqual({ through: '2026-01-01T00:00:09Z', hiddenUnread: 2 });
    expect(toastInfo).toHaveBeenCalledWith('Cleared 3', expect.anything());
    expect(toastOptions().action.label).toBe('Undo');
    expect(toastOptions().duration).toBe(CLEAR_ALL_UNDO_MS);
    expect(dismissAll).not.toHaveBeenCalled();
  });

  it('Undo restores the notifications and never calls the API', () => {
    const { result } = setup();
    act(() => result.current.clearAll.clear(ITEMS));
    act(() => {
      toastOptions().action.onClick();
      toastOptions().onClose();
    });

    expect(toastDismiss).toHaveBeenCalled();
    expect(result.current.pending).toBeNull();
    expect(dismissAll).not.toHaveBeenCalled();
  });

  it('commits when the toast closes without an undo, bounded to the newest seen', async () => {
    const { result } = setup();
    act(() => result.current.clearAll.clear(ITEMS));
    act(() => toastOptions().onClose());

    await waitFor(() => expect(dismissAll).toHaveBeenCalledWith('2026-01-01T00:00:09Z'));
    await waitFor(() => expect(result.current.pending).toBeNull());
  });

  it('reports a failed commit', async () => {
    dismissAll.mockRejectedValueOnce(new Error('boom'));
    const { result } = setup();
    act(() => result.current.clearAll.clear(ITEMS));
    act(() => toastOptions().onClose());

    await waitFor(() => expect(toastError).toHaveBeenCalled());
    await waitFor(() => expect(result.current.pending).toBeNull());
  });

  it('does nothing for an empty panel', () => {
    const { result } = setup();
    act(() => result.current.clearAll.clear([]));
    expect(toastInfo).not.toHaveBeenCalled();
    expect(result.current.pending).toBeNull();
  });
});
