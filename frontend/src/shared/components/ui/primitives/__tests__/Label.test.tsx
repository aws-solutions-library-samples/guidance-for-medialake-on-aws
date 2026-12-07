import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import { Label } from '../Label';
import { Input, TextField } from '../Input';

describe('Label', () => {
  it('renders children', () => {
    render(<Label>Email</Label>);
    expect(screen.getByText('Email')).toBeDefined();
  });

  it('renders as a label element', () => {
    const { container } = render(<Label>Name</Label>);
    expect(container.querySelector('label')).toBeDefined();
  });

  it('applies default styling classes', () => {
    const { container } = render(<Label>Name</Label>);
    const label = container.querySelector('label');
    expect(label?.className).toContain('text-sm');
    expect(label?.className).toContain('font-medium');
  });

  it('merges custom className', () => {
    const { container } = render(<Label className="custom-label">Name</Label>);
    const label = container.querySelector('label');
    expect(label?.className).toContain('custom-label');
  });

  it('passes htmlFor prop', () => {
    const { container } = render(<Label htmlFor="email-input">Email</Label>);
    const label = container.querySelector('label');
    expect(label?.getAttribute('for')).toBe('email-input');
  });
});

describe('Label inside a TextField', () => {
  // A placeholder is not a label (WCAG 1.3.1, 2.5.3). The Label used to be a bare <label>
  // that never joined the TextField's label wiring, so the input was named by its
  // placeholder instead of the visible text.
  it('names the input by the visible label, not the placeholder', () => {
    render(
      <TextField>
        <Label>Review ID</Label>
        <Input placeholder="The review that approved this merge" />
      </TextField>
    );
    const input = screen.getByLabelText('Review ID');
    expect(input.tagName).toBe('INPUT');
    expect(input).toHaveAttribute('placeholder', 'The review that approved this merge');
  });
});
