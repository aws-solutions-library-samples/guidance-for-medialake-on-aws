/**
 * The upload button's three states.
 *
 * Found by post-deploy validation: once every file had landed, "Upload 5 files" stayed
 * blue and enabled. A second press sent nothing, but the button still read as the
 * next step. It now says the batch is done and stops being pressable.
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { UploadButton } from '../UploadButton';

describe('UploadButton', () => {
  it('offers to upload the staged files', () => {
    const onClick = vi.fn();
    render(<UploadButton onClick={onClick} fileCount={3} />);
    const button = screen.getByRole('button');
    expect(button).toBeEnabled();
    expect(button).toHaveAttribute('data-state', 'idle');
    expect(button).toHaveTextContent(/3/);
    fireEvent.click(button);
    expect(onClick).toHaveBeenCalledTimes(1);
  });

  it('shows progress and cannot be pressed while uploading', () => {
    render(<UploadButton onClick={vi.fn()} fileCount={3} isUploading progress={42} disabled />);
    const button = screen.getByRole('button');
    expect(button).toBeDisabled();
    expect(button).toHaveAttribute('data-state', 'uploading');
    expect(button).toHaveTextContent(/42/);
  });

  it('says the batch is done and cannot be pressed again', () => {
    const onClick = vi.fn();
    render(<UploadButton onClick={onClick} fileCount={5} isComplete />);
    const button = screen.getByRole('button');
    expect(button).toBeDisabled();
    expect(button).toHaveAttribute('data-state', 'complete');
    expect(button).not.toHaveTextContent(/5/);
    fireEvent.click(button);
    expect(onClick).not.toHaveBeenCalled();
  });

  it('cannot be pressed with nothing staged', () => {
    render(<UploadButton onClick={vi.fn()} fileCount={0} />);
    expect(screen.getByRole('button')).toBeDisabled();
  });
});
