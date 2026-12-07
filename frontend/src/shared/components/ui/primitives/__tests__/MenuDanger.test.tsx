import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { Menu, MenuItem } from '../Menu';
import { Button } from '../Button';

describe('MenuItem danger variant', () => {
  it('applies the danger token class', async () => {
    const user = userEvent.setup();
    render(
      <Menu menuChildren={<MenuItem variant="danger">Delete</MenuItem>}>
        <Button>Actions</Button>
      </Menu>
    );
    await user.click(screen.getByRole('button', { name: 'Actions' }));
    const item = screen.getByRole('menuitem', { name: 'Delete' });
    expect(item.className).toContain('text-status-error-text');
  });
});
