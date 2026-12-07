import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { Popover } from '../Popover';
import { Button } from '../Button';

describe('Popover', () => {
  it('opens on trigger press and renders content', async () => {
    const user = userEvent.setup();
    render(
      <Popover trigger={<Button>Open</Button>}>
        <div>Panel body</div>
      </Popover>
    );
    expect(screen.queryByText('Panel body')).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Open' }));
    expect(screen.getByText('Panel body')).toBeInTheDocument();
  });
});
