import { describe, expect, it } from 'vitest';
import { parseBoxStats } from '../boxStats';

const answer = {
  files: {
    tracked: 10,
    removedAtSource: 1,
    notCopied: 0,
    exact: true,
  },
  changes: {
    lastCheckedAt: '2026-12-09T12:00:00Z',
    behindSeconds: 90,
    pollIntervalMinutes: 1,
    lastError: { code: 'BOX_SIGN_IN_LOST' },
  },
  lastFullWalkAt: '2026-12-08T00:00:00Z',
  watchedFolders: 3,
  webhooks: {
    mode: 'webhook',
    expected: 3,
    active: 2,
    rootWatched: false,
    lastNotificationAt: '2026-12-09T11:00:00Z',
    lastCheckedAt: '2026-12-09T11:55:00Z',
    problems: [{ folder: '30', code: 'WEBHOOK_REFUSED' }, { folder: '', code: 'x' }, 'x'],
  },
};

describe('parseBoxStats', () => {
  it('reads the worker answer', () => {
    const stats = parseBoxStats(answer);
    expect(stats?.files.tracked).toBe(10);
    // The copy counts and the destination are not Box's own: the shared overview reads them.
    expect(stats?.files).not.toHaveProperty('copied');
    expect(stats).not.toHaveProperty('destination');
    expect(stats?.changes.behindSeconds).toBe(90);
    expect(stats?.changes.lastError).toEqual({ code: 'BOX_SIGN_IN_LOST', message: undefined });
    expect(stats?.watchedFolders).toBe(3);
  });

  it.each([null, undefined, 'x', [], {}, { files: 3 }])('is null for %j', (raw) => {
    expect(parseBoxStats(raw)).toBeNull();
  });

  it('turns missing times into not known, not zero', () => {
    const stats = parseBoxStats({ files: answer.files });
    expect(stats?.changes.lastCheckedAt).toBeNull();
    expect(stats?.changes.behindSeconds).toBeNull();
    expect(stats?.lastFullWalkAt).toBeNull();
    expect(stats?.changes.lastError).toBeNull();
  });

  it('keeps a capped count marked as not exact', () => {
    expect(parseBoxStats({ files: { ...answer.files, exact: false } })?.files.exact).toBe(false);
  });

  it('reads the webhooks: the mode, how many stand and the folders without one', () => {
    expect(parseBoxStats(answer)?.webhooks).toEqual({
      mode: 'webhook',
      expected: 3,
      active: 2,
      rootWatched: false,
      lastNotificationAt: '2026-12-09T11:00:00Z',
      lastCheckedAt: '2026-12-09T11:55:00Z',
      problems: [{ folder: '30', code: 'WEBHOOK_REFUSED' }],
      fallback: null,
    });
  });

  it('reads the asset updates that gave up, and null when the worker does not say', () => {
    const files = { ...answer.files, assetUpdateFailed: 4 };
    expect(parseBoxStats({ files })?.files.assetUpdateFailed).toBe(4);
    expect(parseBoxStats({ files: answer.files })?.files.assetUpdateFailed).toBeNull();
    expect(
      parseBoxStats({ files: { ...answer.files, assetUpdateFailed: 'x' } })?.files.assetUpdateFailed
    ).toBeNull();
  });

  it('reads why a webhook-mode connector stays on the check', () => {
    const fallback = { code: 'WEBHOOK_LIMIT', message: 'More than 1000', folders: 1203 };
    expect(
      parseBoxStats({ files: answer.files, webhooks: { mode: 'webhook', fallback } })?.webhooks
        .fallback
    ).toEqual(fallback);
    expect(
      parseBoxStats({ files: answer.files, webhooks: { mode: 'webhook', fallback: {} } })?.webhooks
        .fallback
    ).toBeNull();
  });

  it('reads a worker without webhook numbers as polling, never as webhook mode', () => {
    expect(parseBoxStats({ files: answer.files })?.webhooks).toEqual({
      mode: 'poll',
      expected: 0,
      active: 0,
      rootWatched: false,
      lastNotificationAt: null,
      lastCheckedAt: null,
      problems: [],
      fallback: null,
    });
    expect(parseBoxStats({ files: answer.files, webhooks: { mode: 'other' } })?.webhooks.mode).toBe(
      'poll'
    );
  });
});
