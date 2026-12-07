/**
 * Unit tests for Chip component.
 */

import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Chip } from '../Chip';

describe('Chip', () => {
  it('renders with default variant', () => {
    render(<Chip>Tag</Chip>);
    const el = screen.getByText('Tag');
    expect(el).toBeDefined();
    expect(el.className).toContain('rounded-full');
    expect(el.className).toContain('border');
    expect(el.className).toContain('text-xs');
  });

  it('applies primary variant classes', () => {
    render(<Chip variant="primary">Primary</Chip>);
    const el = screen.getByText('Primary');
    expect(el.className).toContain('text-[var(--color-primary)]');
  });

  it('does not show close button by default', () => {
    render(<Chip>No close</Chip>);
    expect(screen.queryByRole('button', { name: 'Remove' })).toBeNull();
  });

  it('shows close button when onClose is provided', () => {
    render(<Chip onClose={() => {}}>Dismissible</Chip>);
    expect(screen.getByRole('button', { name: 'Remove' })).toBeDefined();
  });

  it('fires onClose when close button is clicked', async () => {
    const handler = vi.fn();
    const user = userEvent.setup();
    render(<Chip onClose={handler}>Remove me</Chip>);
    await user.click(screen.getByRole('button', { name: 'Remove' }));
    expect(handler).toHaveBeenCalledOnce();
  });

  it('merges custom className', () => {
    render(<Chip className="custom">Styled</Chip>);
    expect(screen.getByText('Styled').className).toContain('custom');
  });
});
