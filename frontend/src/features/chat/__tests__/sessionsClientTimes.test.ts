import { beforeEach, describe, expect, it, vi } from 'vitest';

const { get } = vi.hoisted(() => ({ get: vi.fn() }));
vi.mock('@/shared/api', () => ({ api: { get } }));

import { listServerSessions } from '../api/sessionsClient';

const row = (over: Record<string, unknown>) => ({
  sessionId: 's1',
  title: 't',
  createdAt: '2026-12-13T10:00:00Z',
  updatedAt: '2026-12-13T11:00:00Z',
  messageCount: 1,
  ...over,
});

beforeEach(() => get.mockReset());

describe('listServerSessions times', () => {
  it('reads a good time as epoch milliseconds', async () => {
    get.mockResolvedValue({ data: [row({})] });
    const [s] = await listServerSessions();
    expect(s.updatedAt).toBe(Date.parse('2026-12-13T11:00:00Z'));
  });

  it.each([undefined, null, '', 'not a date'])('turns %s into 0, never NaN', async (bad) => {
    get.mockResolvedValue({ data: [row({ updatedAt: bad, createdAt: bad })] });
    const [s] = await listServerSessions();
    expect(s.updatedAt).toBe(0);
    expect(s.createdAt).toBe(0);
  });
});
