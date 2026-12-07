/**
 * FileNameField Tests
 *
 * `maxSizeMb` used to be read off the field descriptor and then ignored, so an
 * author picking an oversized file got a config that looked accepted. These
 * cover the enforcement and — just as important — that the rejection is
 * REACHABLE: the message has to be associated with the input, not merely
 * rendered next to it.
 */

import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { FileNameField } from '../components/fields/FileNameField';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts ? `${key}:${JSON.stringify(opts)}` : key,
  }),
}));

/** A File whose reported size we control (jsdom won't allocate megabytes). */
function fileOfSize(name: string, bytes: number): File {
  const file = new File(['x'], name, { type: 'application/pdf' });
  Object.defineProperty(file, 'size', { value: bytes });
  return file;
}

const MB = 1024 * 1024;

function renderField(props: Partial<React.ComponentProps<typeof FileNameField>> = {}) {
  const onChange = vi.fn();
  const utils = render(
    <FileNameField label="Attachment" value="" onChange={onChange} maxSizeMb={5} {...props} />
  );
  const input = utils.container.querySelector('input[type="file"]') as HTMLInputElement;
  return { ...utils, input, onChange };
}

describe('FileNameField', () => {
  it('accepts a file within the size limit and stores its name', () => {
    const { input, onChange } = renderField();

    fireEvent.change(input, { target: { files: [fileOfSize('report.pdf', 2 * MB)] } });

    expect(onChange).toHaveBeenCalledWith('report.pdf');
  });

  it('rejects a file over the limit without calling onChange', () => {
    const { input, onChange } = renderField();

    fireEvent.change(input, { target: { files: [fileOfSize('huge.pdf', 9 * MB)] } });

    expect(onChange).not.toHaveBeenCalled();
    // The reason is visible, and carries the limit that was breached.
    expect(screen.getByText(/FORM.FILE_TOO_LARGE/)).toBeInTheDocument();
    expect(screen.getByText(/"maxSizeMb":5/)).toBeInTheDocument();
  });

  it('associates the rejection message with the input', () => {
    const { input } = renderField();

    fireEvent.change(input, { target: { files: [fileOfSize('huge.pdf', 9 * MB)] } });

    // Rendering the message near the input is not enough — a screen-reader user
    // must be able to reach it from the input itself.
    const describedBy = input.getAttribute('aria-describedby');
    expect(describedBy).toBeTruthy();
    const message = document.getElementById(describedBy!.split(' ').pop()!);
    expect(message?.textContent).toMatch(/FORM.FILE_TOO_LARGE/);
    expect(input).toHaveAttribute('aria-invalid', 'true');
  });

  it('keeps a caller-supplied describedby alongside the message', () => {
    const { input } = renderField({ ariaDescribedBy: 'desc-1' });

    fireEvent.change(input, { target: { files: [fileOfSize('huge.pdf', 9 * MB)] } });

    expect(input.getAttribute('aria-describedby')?.split(' ')).toContain('desc-1');
  });

  it('clears the rejection once an acceptable file is picked', () => {
    const { input, onChange } = renderField();

    fireEvent.change(input, { target: { files: [fileOfSize('huge.pdf', 9 * MB)] } });
    expect(screen.getByText(/FORM.FILE_TOO_LARGE/)).toBeInTheDocument();

    fireEvent.change(input, { target: { files: [fileOfSize('small.pdf', 1 * MB)] } });

    expect(onChange).toHaveBeenCalledWith('small.pdf');
    expect(screen.queryByText(/FORM.FILE_TOO_LARGE/)).toBeNull();
  });

  it('enforces nothing when the descriptor declares no limit', () => {
    const { input, onChange } = renderField({ maxSizeMb: null });

    fireEvent.change(input, { target: { files: [fileOfSize('huge.pdf', 900 * MB)] } });

    expect(onChange).toHaveBeenCalledWith('huge.pdf');
  });

  it('shows a form-level error when there is no local rejection', () => {
    renderField({ error: 'Required', showError: true });

    expect(screen.getByText('Required')).toBeInTheDocument();
  });
});
