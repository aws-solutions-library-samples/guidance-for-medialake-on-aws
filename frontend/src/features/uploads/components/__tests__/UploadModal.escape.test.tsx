/**
 * UploadModal — Escape must dismiss the modal mid-upload.
 *
 * Closing during an upload is a non-cancelling "click away" (the batch keeps
 * running on the app-wide manager, the tray shows progress). The backdrop
 * honoured that, but every control inside the dialog was disabled while
 * uploading, so focus fell to <body> and React Aria's Escape handler — which
 * listens inside the overlay — never saw the key. Keep an enabled Close control
 * and move focus to it when the upload starts.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

const manager = {
  uppy: {},
  files: [{ id: 'f1', name: 'a.mp4', size: 10, progress: { percentage: 10 } }],
  totalProgress: 10,
  isUploading: true,
  upload: vi.fn(),
  cancelAll: vi.fn(),
  removeFile: vi.fn(),
  destination: { target: { kind: 'alias', id: 'a1' } },
  setDestination: vi.fn(),
};
vi.mock('../../contexts/UploadManagerContext', () => ({ useUploadManager: () => manager }));
vi.mock('@uppy/react', () => ({
  UppyContextProvider: ({ children }: { children: unknown }) => children,
}));
vi.mock('../UploadDropzone', () => ({ UploadDropzone: () => <div data-testid="dropzone" /> }));
vi.mock('../UploadDestinationPicker', () => ({ UploadDestinationPicker: () => <div /> }));
vi.mock('../UploadFileList', () => ({ UploadFileList: () => <ul /> }));
vi.mock('../UploadButton', () => ({
  UploadButton: (p: { disabled?: boolean }) => (
    <button type="button" disabled={p.disabled}>
      upload
    </button>
  ),
}));

import { UploadModal } from '../UploadModal';

describe('UploadModal mid-upload dismissal', () => {
  it('keeps focus inside the dialog and closes on Escape while uploading', async () => {
    const onClose = vi.fn();
    render(<UploadModal isOpen onClose={onClose} />);
    const dialog = await screen.findByRole('dialog');
    const close = screen.getByRole('button', { name: /close/i });
    expect(close).toBeEnabled();
    await waitFor(() => expect(dialog.contains(document.activeElement)).toBe(true));
    fireEvent.keyDown(document.activeElement!, { key: 'Escape' });
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
    expect(manager.cancelAll).not.toHaveBeenCalled();
  });
});
