/**
 * UploadManagerProvider — in-flight drain lifecycle.
 *
 * A tenant-switch drain waits for the current upload before refreshing the JWT.
 * If the app shell unmounts (sign-out/session loss) while that drain is waiting,
 * the provider must release the waiter and all timers. The old polling drain
 * unregistered its callback but left the already-created interval running while
 * `uploadingRef` stayed true forever, so the drain hung until its 30s timeout.
 */

import { act, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../../hooks/useAssetUpload', () => ({
  useAssetUpload: () => ({
    uppy: {},
    files: [],
    totalProgress: 50,
    isUploading: true,
    upload: vi.fn(),
    cancelAll: vi.fn(),
    removeFile: vi.fn(),
  }),
}));

vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

import { UploadManagerProvider } from '../UploadManagerContext';
import { drainInFlightWork } from '@/shared/utils/inFlightWork';

describe('UploadManagerProvider drain cleanup', () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it('settles an active drain and leaves no timer when the provider unmounts', async () => {
    const view = render(
      <UploadManagerProvider>
        <div>child</div>
      </UploadManagerProvider>
    );

    const drain = drainInFlightWork(30_000);
    let result: boolean | undefined;
    void drain.then((value) => {
      result = value;
    });

    view.unmount();
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(result).toBe(true);
    expect(vi.getTimerCount()).toBe(0);
  });
});
