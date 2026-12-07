/**
 * Unit tests for Avatar component.
 */

import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import { Avatar } from '../Avatar';

describe('Avatar', () => {
  it('renders initials when no src is provided', () => {
    render(<Avatar initials="JD" />);
    expect(screen.getByText('JD')).toBeDefined();
  });

  it('renders fallback "?" when no src or initials', () => {
    render(<Avatar />);
    expect(screen.getByText('?')).toBeDefined();
  });

  it('renders an image when src is provided', () => {
    render(<Avatar src="https://example.com/avatar.jpg" alt="User" />);
    const img = screen.getByRole('img', { name: 'User' });
    expect(img).toBeDefined();
    expect(img.getAttribute('src')).toBe('https://example.com/avatar.jpg');
  });

  it('applies sm size classes', () => {
    const { container } = render(<Avatar size="sm" initials="A" />);
    const el = container.firstElementChild as HTMLElement;
    expect(el.className).toContain('w-8');
    expect(el.className).toContain('h-8');
  });

  it('applies md size classes by default', () => {
    const { container } = render(<Avatar initials="A" />);
    const el = container.firstElementChild as HTMLElement;
    expect(el.className).toContain('w-10');
    expect(el.className).toContain('h-10');
  });

  it('applies lg size classes', () => {
    const { container } = render(<Avatar size="lg" initials="A" />);
    const el = container.firstElementChild as HTMLElement;
    expect(el.className).toContain('w-14');
    expect(el.className).toContain('h-14');
  });

  it('has rounded-full for circular shape', () => {
    const { container } = render(<Avatar initials="A" />);
    const el = container.firstElementChild as HTMLElement;
    expect(el.className).toContain('rounded-full');
  });

  it('uses surface CSS variables for styling', () => {
    const { container } = render(<Avatar initials="A" />);
    const el = container.firstElementChild as HTMLElement;
    expect(el.className).toContain('bg-[var(--surface-bg)]');
    expect(el.className).toContain('border-[var(--surface-border)]');
  });

  it('merges custom className', () => {
    const { container } = render(<Avatar initials="A" className="ring-2" />);
    const el = container.firstElementChild as HTMLElement;
    expect(el.className).toContain('ring-2');
  });
});
