import { afterEach, describe, expect, it, vi } from 'vitest';
import { pollIntervalFor } from '../api';
import { formatBytes, formatWait, formatWaitRange } from '../utils/format';
import { jobProgress } from '../utils/progress';
import { triggerDownload, triggerDownloads } from '../utils/triggerDownload';
import { downloadJobIdOf } from '../hooks/useDownloadNotifications';
import type { DownloadJob } from '../types';

const job = (over: Partial<DownloadJob> = {}): DownloadJob => ({
  jobId: 'j1',
  name: 'Pick',
  kind: 'zip',
  state: 'queued',
  isActive: true,
  fileCount: 2,
  totalBytes: 10,
  createdAt: '2026-11-02T00:00:00Z',
  ...over,
});

describe('triggerDownload', () => {
  afterEach(() => vi.restoreAllMocks());

  it('clicks a hidden anchor for an https URL and removes it', () => {
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    expect(
      triggerDownload({
        url: 'https://bucket.s3.amazonaws.com/k?X-Amz-Signature=x',
        filename: 'a.mov',
      })
    ).toBe(true);
    expect(click).toHaveBeenCalledTimes(1);
    expect(document.querySelectorAll('a').length).toBe(0);
  });

  it('refuses a javascript: URL', () => {
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    expect(triggerDownload({ url: 'javascript:alert(1)', filename: 'x' })).toBe(false);
    expect(click).not.toHaveBeenCalled();
  });

  it('staggers several files so the browser does not drop them', () => {
    vi.useFakeTimers();
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    triggerDownloads([
      { url: 'https://x/1', filename: '1' },
      { url: 'https://x/2', filename: '2' },
      { url: 'https://x/3', filename: '3' },
    ]);
    expect(click).toHaveBeenCalledTimes(1);
    vi.runAllTimers();
    expect(click).toHaveBeenCalledTimes(3);
    vi.useRealTimers();
  });
});

describe('polling', () => {
  it('polls fast while zipping, slowly while restoring, never when settled or awaiting a decision', () => {
    expect(pollIntervalFor(job({ state: 'assembling' }))).toBe(3000);
    expect(pollIntervalFor(job({ state: 'restoring' }))).toBe(60000);
    expect(pollIntervalFor(job({ state: 'rendering' }))).toBe(10000);
    expect(pollIntervalFor(job({ state: 'restore_required' }))).toBe(false);
    expect(pollIntervalFor(job({ state: 'ready' }))).toBe(false);
    expect(pollIntervalFor(undefined)).toBe(false);
  });
});

describe('progress', () => {
  it('runs from the CRC pass into assembly without going backwards', () => {
    expect(jobProgress(job({ state: 'hashing', crcTotal: 4, crcDone: 4 }))).toBe(50);
    expect(jobProgress(job({ state: 'assembling', partsTotal: 10, partsDone: 0 }))).toBe(50);
    expect(jobProgress(job({ state: 'assembling', partsTotal: 10, partsDone: 10 }))).toBe(100);
    expect(jobProgress(job({ state: 'restoring' }))).toBeNull();
    expect(
      jobProgress(job({ state: 'rendering', renderTotal: 4, renderDone: 1, renderFailed: 1 }))
    ).toBe(50);
    expect(jobProgress(job({ state: 'rendering' }))).toBeNull();
  });
});

describe('format', () => {
  it('sizes and waits', () => {
    expect(formatBytes(0, 'en')).toMatch(/0\s*byte/);
    expect(formatBytes(5 * 1024 ** 3, 'en')).toMatch(/5(\.0)?\s*GB/);
    expect(formatWait(5, 'en')).toMatch(/5\s*min/);
    expect(formatWait(300, 'en')).toMatch(/5\s*hr/);
    expect(formatWait(2880, 'en')).toMatch(/2\s*day/);
    expect(formatWaitRange(180, 300, 'en')).toMatch(/3\s*hr.*5\s*hr/);
  });
});

describe('download notifications', () => {
  it('recognises a download notification by its metadata', () => {
    expect(downloadJobIdOf({ metadata: { kind: 'download', jobId: 'j9' } })).toBe('j9');
    expect(downloadJobIdOf({ metadata: { kind: 'pipeline', jobId: 'j9' } })).toBeNull();
    expect(downloadJobIdOf(null)).toBeNull();
  });
});
