import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const session: { user: { id: string; tenantId: string } | null } = {
  user: { id: 'u-1', tenantId: 't-1' },
};
vi.mock('@/features/auth/store/authStore', () => ({ getAuthSession: () => session }));
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

import {
  capabilitiesSnapshotKey,
  readCapabilitiesSnapshot,
  writeCapabilitiesSnapshot,
} from '../capabilitiesSnapshot';
import type { SearchCapabilities } from '../../types';

const caps = { targets: ['asset'] } as unknown as SearchCapabilities;

describe('capabilities snapshot', () => {
  beforeEach(() => {
    localStorage.clear();
    session.user = { id: 'u-1', tenantId: 't-1' };
  });
  afterEach(() => localStorage.clear());

  it('round-trips per profile with the write time', () => {
    writeCapabilitiesSnapshot(undefined, caps, 1000);
    writeCapabilitiesSnapshot('p-1', { ...caps, targets: ['moment'] } as never, 2000);
    expect(readCapabilitiesSnapshot(undefined)).toEqual({ data: caps, updatedAt: 1000 });
    expect(readCapabilitiesSnapshot('p-1')?.updatedAt).toBe(2000);
    expect(readCapabilitiesSnapshot('p-2')).toBeUndefined();
  });

  it('is scoped by tenant and user: another identity never reads it', () => {
    writeCapabilitiesSnapshot(undefined, caps, 1000);
    session.user = { id: 'u-1', tenantId: 't-2' };
    expect(readCapabilitiesSnapshot(undefined)).toBeUndefined();
    session.user = { id: 'u-2', tenantId: 't-1' };
    expect(readCapabilitiesSnapshot(undefined)).toBeUndefined();
  });

  it('does nothing without a signed-in tenant user', () => {
    session.user = null;
    expect(capabilitiesSnapshotKey(undefined)).toBeNull();
    writeCapabilitiesSnapshot(undefined, caps);
    expect(localStorage.length).toBe(0);
    expect(readCapabilitiesSnapshot(undefined)).toBeUndefined();
  });

  it('ignores corrupt or shape-less entries', () => {
    localStorage.setItem(capabilitiesSnapshotKey(undefined)!, '{not json');
    expect(readCapabilitiesSnapshot(undefined)).toBeUndefined();
    localStorage.setItem(capabilitiesSnapshotKey(undefined)!, JSON.stringify({ data: caps }));
    expect(readCapabilitiesSnapshot(undefined)).toBeUndefined();
  });
});
