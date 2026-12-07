/**
 * Unit tests for Badge component.
 */

import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import { Badge } from '../Badge';

describe('Badge', () => {
  it('renders with default variant', () => {
    render(<Badge>Default</Badge>);
    const el = screen.getByText('Default');
    expect(el).toBeDefined();
    expect(el.className).toContain('bg-[var(--surface-bg)]');
    expect(el.className).toContain('text-xs');
    expect(el.className).toContain('rounded-full');
    expect(el.className).toContain('border');
  });

  it('applies primary variant classes', () => {
    render(<Badge variant="primary">Primary</Badge>);
    const el = screen.getByText('Primary');
    expect(el.className).toContain('text-[var(--color-primary)]');
  });

  it('applies success variant classes', () => {
    render(<Badge variant="success">Success</Badge>);
    const el = screen.getByText('Success');
    expect(el.className).toContain('text-status-success-text');
  });

  it('applies warning variant classes', () => {
    render(<Badge variant="warning">Warning</Badge>);
    const el = screen.getByText('Warning');
    expect(el.className).toContain('text-status-warning-text');
  });

  it('applies danger variant classes', () => {
    render(<Badge variant="danger">Danger</Badge>);
    const el = screen.getByText('Danger');
    expect(el.className).toContain('text-status-error-text');
  });

  it('merges custom className', () => {
    render(<Badge className="extra-class">Styled</Badge>);
    expect(screen.getByText('Styled').className).toContain('extra-class');
  });
});
