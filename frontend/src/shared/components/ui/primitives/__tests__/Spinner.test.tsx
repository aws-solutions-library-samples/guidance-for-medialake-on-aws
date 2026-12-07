/**
 * Unit tests for Spinner component.
 */

import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import { Spinner } from '../Spinner';

describe('Spinner', () => {
  it('renders with role="status"', () => {
    render(<Spinner />);
    expect(screen.getByRole('status')).toBeDefined();
  });

  it('has default "Loading" accessible label', () => {
    render(<Spinner />);
    expect(screen.getByRole('status').getAttribute('aria-label')).toBe('Loading');
  });

  it('accepts custom label', () => {
    render(<Spinner label="Processing" />);
    expect(screen.getByRole('status').getAttribute('aria-label')).toBe('Processing');
  });

  it('includes sr-only text for screen readers', () => {
    render(<Spinner label="Saving" />);
    expect(screen.getByText('Saving')).toBeDefined();
  });

  it('applies sm size classes', () => {
    render(<Spinner size="sm" />);
    const el = screen.getByRole('status');
    expect(el.className).toContain('w-4');
    expect(el.className).toContain('h-4');
  });

  it('applies md size classes by default', () => {
    render(<Spinner />);
    const el = screen.getByRole('status');
    expect(el.className).toContain('w-6');
    expect(el.className).toContain('h-6');
  });

  it('applies lg size classes', () => {
    render(<Spinner size="lg" />);
    const el = screen.getByRole('status');
    expect(el.className).toContain('w-10');
    expect(el.className).toContain('h-10');
  });

  it('uses CSS animation class', () => {
    render(<Spinner />);
    expect(screen.getByRole('status').className).toContain('animate-spin');
  });

  it('uses primary color from CSS variables', () => {
    render(<Spinner />);
    expect(screen.getByRole('status').className).toContain('border-[var(--color-primary)]');
  });

  it('merges custom className', () => {
    render(<Spinner className="my-spinner" />);
    expect(screen.getByRole('status').className).toContain('my-spinner');
  });
});
