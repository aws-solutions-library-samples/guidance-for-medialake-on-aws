/**
 * Realtime toast presenter: individual toasts in normal traffic, one summary
 * toast (refreshed in place, at most once per second) during a burst.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';

const toastMock = vi.hoisted(() => ({ info: vi.fn(), error: vi.fn(), dismiss: vi.fn() }));
vi.mock('@/shared/toast', () => ({ toast: toastMock }));
const openPanel = vi.hoisted(() => vi.fn());
vi.mock('../../store', () => ({ getNotificationUIActions: () => ({ openPanel }) }));

import {
  createNotificationToastPresenter,
  REALTIME_FAILURE_TOAST_MS,
  SUMMARY_REFRESH_MS,
  SUMMARY_TOAST_ID,
} from '../notificationToasts';
import { BURST_THRESHOLD } from '../toastBurstGate';
import type { Notification } from '../../types';

const note = (i: number, type: Notification['type'] = 'job_completed'): Notification =>
  ({
    notificationId: `id-${i}`,
    type,
    title: `Job ${i}`,
    body: 'body',
    priority: 'normal',
    read: false,
    createdAt: new Date().toISOString(),
  }) as unknown as Notification;

type ToastOpts = {
  id?: string;
  duration?: number;
  description?: string;
  action?: { onClick: () => void };
  onClose?: () => void;
};
const summaryCalls = () =>
  toastMock.info.mock.calls.filter(([, o]) => (o as ToastOpts)?.id === SUMMARY_TOAST_ID);

describe('notification toast presenter', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.clearAllMocks();
  });
  afterEach(() => vi.useRealTimers());

  it('shows each notification individually in normal traffic', () => {
    const p = createNotificationToastPresenter();
    p.present(note(1));
    expect(toastMock.info).toHaveBeenCalledWith(
      'Job 1',
      expect.objectContaining({ id: 'notification:id-1' })
    );
    p.dispose();
  });

  it('gives realtime failure toasts a finite duration', () => {
    const p = createNotificationToastPresenter();
    p.present(note(1, 'job_failed'));
    expect(toastMock.error).toHaveBeenCalledWith(
      'Job 1',
      expect.objectContaining({ duration: REALTIME_FAILURE_TOAST_MS })
    );
    p.dispose();
  });

  it('folds a 500-message burst into one summary toast with the final count', () => {
    const p = createNotificationToastPresenter();
    for (let i = 0; i < 500; i++) p.present(note(i, i % 10 === 0 ? 'job_failed' : 'job_completed'));
    const individual = toastMock.info.mock.calls.length + toastMock.error.mock.calls.length;
    // Threshold individual toasts + one immediate summary; the rest wait for the refresh.
    expect(individual).toBe(BURST_THRESHOLD + 1);
    vi.advanceTimersByTime(SUMMARY_REFRESH_MS);
    const calls = summaryCalls();
    const last = calls[calls.length - 1];
    expect(String(last[0])).toContain('497');
    expect((last[1] as ToastOpts).description).toContain('49');
    // Nothing pending: no further refreshes.
    const before = summaryCalls().length;
    vi.advanceTimersByTime(SUMMARY_REFRESH_MS * 5);
    expect(summaryCalls().length).toBe(before);
    p.dispose();
  });

  it('refreshes the summary at most once per interval', () => {
    const p = createNotificationToastPresenter();
    for (let s = 0; s < 5; s++) {
      for (let i = 0; i < 50; i++) p.present(note(s * 100 + i));
      vi.advanceTimersByTime(SUMMARY_REFRESH_MS);
    }
    expect(summaryCalls().length).toBeLessThanOrEqual(6);
    p.dispose();
  });

  it('does not bring the summary back after the user dismisses it during the burst', () => {
    const p = createNotificationToastPresenter();
    for (let i = 0; i <= BURST_THRESHOLD; i++) p.present(note(i));
    const first = summaryCalls()[0][1] as ToastOpts;
    first.onClose!(); // user closes it
    for (let i = 10; i < 100; i++) p.present(note(i));
    vi.advanceTimersByTime(SUMMARY_REFRESH_MS * 3);
    expect(summaryCalls()).toHaveLength(1);
    p.dispose();
  });

  it('opens the notification center from the summary action', () => {
    const p = createNotificationToastPresenter();
    for (let i = 0; i <= BURST_THRESHOLD; i++) p.present(note(i));
    (summaryCalls()[0][1] as ToastOpts).action!.onClick();
    expect(openPanel).toHaveBeenCalled();
    expect(toastMock.dismiss).toHaveBeenCalledWith(SUMMARY_TOAST_ID);
    p.dispose();
  });
});
