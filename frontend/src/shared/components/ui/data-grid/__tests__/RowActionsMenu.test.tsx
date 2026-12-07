import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { RowActions } from '../components/RowActions';
import type { RowAction } from '../types';

interface Row {
  id: string;
}
const row: Row = { id: 'a' };

describe('RowActions menu variant', () => {
  it('renders a kebab trigger and runs an action from the menu', async () => {
    const onDelete = vi.fn();
    const user = userEvent.setup();
    const actions: RowAction<Row>[] = [
      { id: 'edit', label: 'Edit', onAction: vi.fn() },
      { id: 'del', label: 'Delete', onAction: onDelete, variant: 'danger' },
    ];
    render(<RowActions row={row} actions={actions} variant="menu" />);
    await user.click(screen.getByRole('button', { name: /actions/i }));
    await user.click(screen.getByRole('menuitem', { name: 'Delete' }));
    expect(onDelete).toHaveBeenCalledWith(row);
  });
});
