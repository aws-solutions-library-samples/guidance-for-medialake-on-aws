import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import { Header } from '../Header';

describe('Header', () => {
  it('renders children', () => {
    render(<Header>Section Title</Header>);
    expect(screen.getByText('Section Title')).toBeDefined();
  });

  it('renders as a header element', () => {
    const { container } = render(<Header>Title</Header>);
    expect(container.querySelector('header')).toBeDefined();
  });

  it('applies default styling classes', () => {
    const { container } = render(<Header>Title</Header>);
    const header = container.querySelector('header');
    expect(header?.className).toContain('text-xs');
    expect(header?.className).toContain('font-semibold');
  });

  it('merges custom className', () => {
    const { container } = render(<Header className="custom-class">Title</Header>);
    const header = container.querySelector('header');
    expect(header?.className).toContain('custom-class');
  });
});
