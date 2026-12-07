/**
 * UploadManagerProvider — progress must not re-render the app shell.
 *
 * Measured on a compiled production build (test deployment, backend): during one 60 MB
 * upload `AppLayoutInner` re-rendered 31 times — once per Uppy progress tick —
 * because it read the single upload context only for `isModalOpen` /
 * `openModal` / `closeModal`, while the same value object also carried
 * `files` / `totalProgress`. The shell needs only the controls; the tray and
 * modal need the progress.
 */

import { act, render } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

let setProgress: (p: number) => void = () => {};

vi.mock('../../hooks/useAssetUpload', async () => {
  const React = await import('react');
  const uppy = {};
  const upload = () => Promise.resolve();
  const noop = () => {};
  return {
    useAssetUpload: () => {
      const [totalProgress, set] = React.useState(0);
      setProgress = set;
      return {
        uppy,
        files: [{ id: 'f1', progress: { percentage: totalProgress } }],
        totalProgress,
        isUploading: true,
        upload,
        cancelAll: noop,
        removeFile: noop,
      };
    },
  };
});

vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

import {
  UploadManagerProvider,
  useUploadManager,
  useUploadModalControls,
} from '../UploadManagerContext';

describe('UploadManagerProvider render boundaries', () => {
  it('does not re-render modal-control consumers on progress ticks', () => {
    const controlRenders = vi.fn();
    const progressSeen: number[] = [];
    function Shell() {
      const { isModalOpen } = useUploadModalControls();
      controlRenders(isModalOpen);
      return null;
    }
    function Tray() {
      progressSeen.push(useUploadManager().totalProgress);
      return null;
    }
    const shell = <Shell />;
    const tray = <Tray />;
    render(
      <UploadManagerProvider>
        {shell}
        {tray}
      </UploadManagerProvider>
    );
    const before = controlRenders.mock.calls.length;

    act(() => setProgress(25));
    act(() => setProgress(50));
    act(() => setProgress(75));

    expect(controlRenders.mock.calls.length).toBe(before);
    // The progress surface still sees every tick.
    expect(progressSeen.slice(-3)).toEqual([25, 50, 75]);
  });

  it('still re-renders control consumers when the modal opens', () => {
    function Shell() {
      const { isModalOpen, openModal } = useUploadModalControls();
      return (
        <button type="button" onClick={openModal}>
          {isModalOpen ? 'open' : 'closed'}
        </button>
      );
    }
    const view = render(
      <UploadManagerProvider>
        <Shell />
      </UploadManagerProvider>
    );
    act(() => view.getByRole('button').click());
    expect(view.getByRole('button').textContent).toBe('open');
  });
});
