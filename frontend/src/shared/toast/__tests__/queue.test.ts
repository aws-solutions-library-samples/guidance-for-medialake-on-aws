/**
 * Queue bounds and dismiss-all, exercised against the real React Aria queue.
 *
 * Regression for the overload bug: React Aria's queue is unbounded and promotes
 * the next waiting toast whenever one closes, so a burst of hundreds took one
 * manual close per toast to clear and dismiss-all left the backlog behind.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { toastQueue, enqueue, dequeue, getQueuedCount } from '../queue';
import { MAX_QUEUED, MAX_VISIBLE } from '../policy';
import type { ToastContent } from '../types';

const content = (id?: string): ToastContent => ({
  id,
  severity: 'info',
  title: id ?? 'toast',
  closable: true,
});

/** Close the top visible toast until none are visible; return how many closes it took. */
function closeAllByHand(limit = 1000): number {
  let closes = 0;
  while (toastQueue.visibleToasts.length > 0 && closes < limit) {
    toastQueue.close(toastQueue.visibleToasts[0].key);
    closes++;
  }
  return closes;
}

describe('toast queue bounds', () => {
  beforeEach(() => dequeue());
  afterEach(() => dequeue());

  it('holds at most MAX_QUEUED toasts however many are added', () => {
    for (let i = 0; i < 500; i++) enqueue(content(`n:${i}`), { timeout: 6000 });
    expect(toastQueue.visibleToasts).toHaveLength(MAX_VISIBLE);
    expect(getQueuedCount()).toBe(MAX_QUEUED);
  });

  it('lets the user clear a 500-toast burst by hand in MAX_QUEUED closes', () => {
    for (let i = 0; i < 500; i++) enqueue(content(`n:${i}`), { timeout: 6000 });
    expect(closeAllByHand()).toBe(MAX_QUEUED);
    expect(getQueuedCount()).toBe(0);
  });

  it('keeps the newest toasts visible and drops the oldest waiting ones', () => {
    for (let i = 0; i < 20; i++) enqueue(content(`n:${i}`), { timeout: 6000 });
    expect(toastQueue.visibleToasts.map((t) => t.content.id)).toEqual(['n:19', 'n:18', 'n:17']);
  });

  it('drops an auto-dismissing waiting toast before a persistent one', () => {
    enqueue(content('persistent-old'), {}); // no timeout → persistent
    for (let i = 0; i < MAX_QUEUED; i++) enqueue(content(`n:${i}`), { timeout: 6000 });
    expect(getQueuedCount()).toBe(MAX_QUEUED);
    // Close the newest visible toasts; the persistent one is still waiting behind them.
    closeAllByHand(MAX_VISIBLE);
    expect(toastQueue.visibleToasts.map((t) => t.content.id)).toContain('persistent-old');
  });

  it('calls onClose for toasts dropped by the bound', () => {
    const onClose = vi.fn();
    enqueue(content('first'), { timeout: 6000, onClose });
    for (let i = 0; i < MAX_QUEUED; i++) enqueue(content(`n:${i}`), { timeout: 6000 });
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('dismiss-all empties the visible toasts and the waiting backlog', () => {
    for (let i = 0; i < 50; i++) enqueue(content(`n:${i}`), { timeout: 6000 });
    dequeue();
    expect(toastQueue.visibleToasts).toHaveLength(0);
    expect(getQueuedCount()).toBe(0);
  });

  it('replacing a toast by id keeps a single instance addressable by that id', () => {
    enqueue(content('same'), { timeout: 6000 });
    enqueue(content('same'), { timeout: 6000 });
    expect(getQueuedCount()).toBe(1);
    dequeue('same');
    expect(getQueuedCount()).toBe(0);
  });

  it('skips the view transition for updates that arrive in a burst', () => {
    const startViewTransition = vi.fn((cb: () => void) => cb());
    (document as unknown as { startViewTransition: unknown }).startViewTransition =
      startViewTransition;
    // Start well after the beforeEach cleanup so the first add is not "in a burst".
    const start = Date.now() + 60_000;
    vi.useFakeTimers();
    vi.setSystemTime(start);
    try {
      for (let i = 0; i < 10; i++) enqueue(content(`b:${i}`), { timeout: 6000 });
      // Only the first update of the burst animates.
      expect(startViewTransition).toHaveBeenCalledTimes(1);
      vi.setSystemTime(start + 5_000);
      enqueue(content('later'), { timeout: 6000 });
      expect(startViewTransition).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
      delete (document as unknown as { startViewTransition?: unknown }).startViewTransition;
    }
  });
});
