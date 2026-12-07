/**
 * EditableField blur/action ordering.
 *
 * In the browser an action-button click blurs the input before `click` runs.
 * The old blur handler captured `isEditing=true` and scheduled `handleSave` for
 * 150ms later. Cancel therefore saved the canceled value. Save is also covered
 * to ensure the internal-focus guard does not suppress the explicit action.
 */

import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { EditableField } from '../EditableField';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

describe('EditableField blur/action ordering', () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  function beginEdit(onSave: (value: string) => Promise<void> | void) {
    render(<EditableField label="Title" value="before" isEditable onSave={onSave} />);
    fireEvent.click(screen.getByRole('button', { name: 'FIELD.EDIT_FIELD' }));
    const input = screen.getByRole('textbox');
    fireEvent.change(input, { target: { value: 'after' } });
    return input;
  }

  it('does not save a canceled value after the input blurs onto Cancel', async () => {
    const onSave = vi.fn();
    const input = beginEdit(onSave);
    const cancel = screen.getByRole('button', { name: 'ACTIONS.CANCEL' });

    // Native ordering for clicking the button: blur, then click.
    fireEvent.blur(input, { relatedTarget: cancel });
    fireEvent.click(cancel);
    await act(async () => vi.advanceTimersByTimeAsync(200));

    expect(onSave).not.toHaveBeenCalled();
    expect(screen.getByText('before')).toBeInTheDocument();
  });

  it('saves exactly once when the input blurs onto Save', async () => {
    const onSave = vi.fn().mockResolvedValue(undefined);
    const input = beginEdit(onSave);
    const save = screen.getByRole('button', { name: 'ACTIONS.SAVE' });

    fireEvent.blur(input, { relatedTarget: save });
    fireEvent.click(save);
    await act(async () => {
      await Promise.resolve();
      await vi.advanceTimersByTimeAsync(200);
    });

    expect(onSave).toHaveBeenCalledTimes(1);
    expect(onSave).toHaveBeenCalledWith('after');
  });
});
