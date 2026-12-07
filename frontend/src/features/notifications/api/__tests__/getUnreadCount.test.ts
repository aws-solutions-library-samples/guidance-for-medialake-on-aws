/**
 * getUnreadCount envelope-unwrap regression.
 *
 * The REST API wraps success payloads as `{ data: {...}, meta: {...} }`. If the
 * client returns the raw envelope for unread-count, the bell reads
 * `data?.count` === undefined and the badge silently shows 0 even when the
 * center lists unread notifications. This test pins the unwrap so the badge
 * always reflects the real count.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';

// api must be mocked before importing the client module.
vi.mock('@/shared/api', () => ({
  api: { get: vi.fn() },
  ApiError: { isApiError: () => false },
  // Force the real (non-mock) branch of shouldUseMock().
  isApiClientInitialized: () => true,
}));

import { api } from '@/shared/api';
import { notificationApi } from '../client';

describe('notificationApi.getUnreadCount — envelope unwrap', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('unwraps { data: { count } } so the returned shape is { count }', async () => {
    (api.get as ReturnType<typeof vi.fn>).mockResolvedValue({
      data: { count: 3 },
      meta: { timestamp: 'x', requestId: 'y', correlationId: 'z' },
    });

    const result = await notificationApi.getUnreadCount();

    expect(result).toEqual({ count: 3 });
    // The bell reads `data?.count`; assert it's a top-level number, not nested.
    expect(result.count).toBe(3);
  });

  it('calls the unread-count endpoint', async () => {
    (api.get as ReturnType<typeof vi.fn>).mockResolvedValue({ data: { count: 0 } });
    await notificationApi.getUnreadCount();
    expect(api.get).toHaveBeenCalledWith('notifications/unread-count');
  });
});
