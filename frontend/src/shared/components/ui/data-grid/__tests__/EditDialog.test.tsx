import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { z } from 'zod';
import { EditDialog, type EditFormConfig } from '../components/EditDialog';

// Control the dirty-guard confirm dialog.
const mockConfirm = vi.fn();
vi.mock('@/shared/components/feedback', () => ({
  confirm: (...args: unknown[]) => mockConfirm(...args),
}));

interface Row {
  id: string;
  name: string;
}

function makeConfig(onSubmit = vi.fn()): EditFormConfig<Row> {
  return {
    title: 'Edit',
    schema: z.object({ name: z.string().min(1, 'Required') }),
    fields: [{ name: 'name', label: 'Name', type: 'text' }],
    getValues: (r) => ({ name: r.name }),
    onSubmit,
  };
}

describe('EditDialog', () => {
  afterEach(() => vi.clearAllMocks());

  it('seeds the form from the row and submits the edited values, then closes', async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn().mockResolvedValue(undefined);
    const onClose = vi.fn();
    render(
      <EditDialog row={{ id: 'a', name: 'Ann' }} config={makeConfig(onSubmit)} onClose={onClose} />
    );

    const input = screen.getByRole('textbox');
    expect(input).toHaveValue('Ann');

    await user.clear(input);
    await user.type(input, 'Bob');
    await user.click(screen.getByRole('button', { name: /save/i }));

    expect(onSubmit).toHaveBeenCalledWith({ name: 'Bob' }, { id: 'a', name: 'Ann' });
    expect(onClose).toHaveBeenCalled();
  });

  it('blocks submit and shows a validation message when the schema fails', async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn();
    render(
      <EditDialog row={{ id: 'a', name: 'Ann' }} config={makeConfig(onSubmit)} onClose={vi.fn()} />
    );

    await user.clear(screen.getByRole('textbox'));
    await user.click(screen.getByRole('button', { name: /save/i }));

    expect(await screen.findByText('Required')).toBeInTheDocument();
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it('dirty-guards on close: declining the discard keeps the dialog open', async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    mockConfirm.mockResolvedValueOnce(false);
    render(<EditDialog row={{ id: 'a', name: 'Ann' }} config={makeConfig()} onClose={onClose} />);

    await user.type(screen.getByRole('textbox'), 'x'); // make it dirty
    await user.click(screen.getByRole('button', { name: /cancel/i }));

    expect(mockConfirm).toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();
  });

  it('closes without a confirm when the form is pristine', async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    render(<EditDialog row={{ id: 'a', name: 'Ann' }} config={makeConfig()} onClose={onClose} />);

    await user.click(screen.getByRole('button', { name: /cancel/i }));
    expect(mockConfirm).not.toHaveBeenCalled();
    expect(onClose).toHaveBeenCalled();
  });

  it('preserves in-progress input across a parent re-render with a churning config', async () => {
    // The row identity is stable; the config object is recreated each render
    // (simulates a consumer whose useMemo depends on an unstable mutation object).
    const STABLE_ROW = { id: 'a', name: 'Ann' };
    const user = userEvent.setup();
    const { rerender } = render(
      <EditDialog row={STABLE_ROW} config={makeConfig()} onClose={vi.fn()} />
    );

    const input = screen.getByRole('textbox');
    await user.clear(input);
    await user.type(input, 'Bob');

    // Parent re-renders with a fresh config object (same row).
    rerender(<EditDialog row={STABLE_ROW} config={makeConfig()} onClose={vi.fn()} />);

    // The reset effect must NOT re-fire on a config-only change and revert input.
    expect(screen.getByRole('textbox')).toHaveValue('Bob');
  });
});
