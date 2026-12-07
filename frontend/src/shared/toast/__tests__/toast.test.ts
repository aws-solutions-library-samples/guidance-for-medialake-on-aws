/**
 * Shared toast singleton behavior — severity routing, dedupe, policy mapping.
 * Mocks the queue layer so we assert what content/timeout the API enqueues.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';

const { enqueueMock, dequeueMock } = vi.hoisted(() => ({
  enqueueMock: vi.fn(() => 'k1'),
  dequeueMock: vi.fn(),
}));
vi.mock('../queue', () => ({ enqueue: enqueueMock, dequeue: dequeueMock }));
vi.mock('@/utils/logger', () => ({ logger: { info: vi.fn(), warn: vi.fn(), error: vi.fn() } }));

import { toast } from '../toast';

/** Grab the (content, options) of the Nth enqueue call. */
const call = (n = 0) => {
  const c = enqueueMock.mock.calls[n] as unknown as [
    import('../types').ToastContent,
    { timeout?: number },
  ];
  return { content: c[0], options: c[1] };
};

describe('shared toast singleton (React Aria queue)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.useFakeTimers();
  });

  it('enqueues the correct severity + title', () => {
    toast.success('Saved');
    expect(call().content.severity).toBe('success');
    expect(call().content.title).toBe('Saved');
  });

  it('is callable for a default (info) toast', () => {
    toast('hello');
    expect(call().content.severity).toBe('info');
  });

  it('applies the success policy duration (5s)', () => {
    toast.success('ok');
    expect(call().options.timeout).toBe(5000);
  });

  it('errors are persistent (no finite timeout) + closable', () => {
    toast.error('boom');
    expect(call().options.timeout).toBeUndefined(); // Infinity → undefined (persistent)
    expect(call().content.closable).toBe(true);
  });

  it('dedupes identical severity+message within the window', () => {
    toast.error('same');
    toast.error('same'); // suppressed
    expect(enqueueMock).toHaveBeenCalledTimes(1);
    vi.advanceTimersByTime(3100);
    toast.error('same');
    expect(enqueueMock).toHaveBeenCalledTimes(2);
  });

  it('does NOT dedupe when an id is provided (update/replace flows)', () => {
    toast.loading('working', { id: 'x' });
    toast.success('done', { id: 'x' });
    expect(enqueueMock).toHaveBeenCalledTimes(2);
  });

  it('carries task progress + lifetime-progress flags to the renderer', () => {
    toast.info('importing', { progress: 42 });
    expect(call().content.progress).toBe(42);
    enqueueMock.mockClear();
    toast.info('waiting', { showLifetimeProgress: true, duration: 4000 });
    expect(call().content.showLifetimeProgress).toBe(true);
    expect(call().content.lifetimeMs).toBe(4000);
  });

  it('dismiss delegates to the queue', () => {
    toast.dismiss('abc');
    expect(dequeueMock).toHaveBeenCalledWith('abc');
  });

  it('promise shows loading then resolves to success', async () => {
    const p = Promise.resolve('ok');
    toast.promise(p, { loading: 'load', success: 'done', error: 'err' });
    expect(call(0).content.severity).toBe('loading');
    await p;
    // microtask flush
    await Promise.resolve();
    const severities = (
      enqueueMock.mock.calls as unknown as [import('../types').ToastContent][]
    ).map((c) => c[0].severity);
    expect(severities).toContain('success');
  });
});
