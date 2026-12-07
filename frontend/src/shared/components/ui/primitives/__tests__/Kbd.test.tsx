/**
 * Unit tests for Kbd component.
 */

import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import { Kbd } from '../Kbd';

describe('Kbd', () => {
  it('renders children as a single <kbd> element', () => {
    render(<Kbd>K</Kbd>);
    const el = screen.getByText('K');
    expect(el.tagName).toBe('KBD');
  });

  it('uses monospace font', () => {
    render(<Kbd>Esc</Kbd>);
    expect(screen.getByText('Esc').className).toContain('font-mono');
  });

  it('uses surface CSS variables for styling', () => {
    render(<Kbd>Enter</Kbd>);
    const el = screen.getByText('Enter');
    expect(el.className).toContain('bg-[var(--surface-bg)]');
    expect(el.className).toContain('border');
    expect(el.className).toContain('border-[var(--surface-border)]');
  });

  it('renders multiple keys when keys prop is provided', () => {
    render(<Kbd keys={['⌘', 'K']} />);
    expect(screen.getByText('⌘').tagName).toBe('KBD');
    expect(screen.getByText('K').tagName).toBe('KBD');
  });

  it('merges custom className', () => {
    render(<Kbd className="custom-kbd">X</Kbd>);
    expect(screen.getByText('X').className).toContain('custom-kbd');
  });
});
