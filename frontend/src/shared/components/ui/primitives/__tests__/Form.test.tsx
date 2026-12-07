/**
 * Unit tests for Form RAC wrapper.
 *
 * Validates rendering, flex layout, className merging, and onSubmit handling.
 */

import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Form } from '../Form';

describe('Form', () => {
  it('renders a form element', () => {
    render(<Form aria-label="Test form">content</Form>);
    expect(screen.getByRole('form', { name: 'Test form' })).toBeDefined();
  });

  it('applies flex column layout classes', () => {
    render(<Form aria-label="Test form">content</Form>);
    const form = screen.getByRole('form', { name: 'Test form' });
    expect(form.className).toContain('flex');
    expect(form.className).toContain('flex-col');
    expect(form.className).toContain('gap-4');
  });

  it('merges additional className', () => {
    render(
      <Form aria-label="Test form" className="custom-form">
        content
      </Form>
    );
    const form = screen.getByRole('form', { name: 'Test form' });
    expect(form.className).toContain('custom-form');
  });

  it('renders children', () => {
    render(
      <Form aria-label="Test form">
        <input type="text" aria-label="Name" />
      </Form>
    );
    expect(screen.getByRole('textbox', { name: 'Name' })).toBeDefined();
  });

  it('calls onSubmit when submitted', async () => {
    const handler = vi.fn((e: React.FormEvent) => e.preventDefault());
    const user = userEvent.setup();
    render(
      <Form aria-label="Test form" onSubmit={handler}>
        <button type="submit">Submit</button>
      </Form>
    );
    await user.click(screen.getByRole('button', { name: 'Submit' }));
    expect(handler).toHaveBeenCalledOnce();
  });
});
