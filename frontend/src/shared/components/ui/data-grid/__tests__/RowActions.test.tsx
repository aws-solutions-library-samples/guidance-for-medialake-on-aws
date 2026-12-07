import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { RowActions } from '../components/RowActions';
import type { RowAction } from '../types';

interface Row {
  id: string;
}
const row: Row = { id: 'a' };

describe('RowActions (inline)', () => {
  it('renders one button per visible action and fires onAction', async () => {
    const onView = vi.fn();
    const actions: RowAction<Row>[] = [
      { id: 'view', label: 'View', onAction: onView },
      { id: 'hidden', label: 'Nope', onAction: vi.fn(), isHidden: () => true },
    ];
    render(<RowActions row={row} actions={actions} variant="inline" />);

    const btn = screen.getByRole('button', { name: 'View' });
    expect(btn).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Nope' })).toBeNull();

    await userEvent.click(btn);
    expect(onView).toHaveBeenCalledWith(row);
  });

  it('renders nothing when all actions are hidden', () => {
    const actions: RowAction<Row>[] = [
      { id: 'x', label: 'X', onAction: vi.fn(), isHidden: () => true },
    ];
    const { container } = render(<RowActions row={row} actions={actions} variant="inline" />);
    expect(container).toBeEmptyDOMElement();
  });
});
