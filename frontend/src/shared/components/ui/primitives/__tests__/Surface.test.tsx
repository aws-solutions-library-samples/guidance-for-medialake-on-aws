/**
 * Unit tests for Surface component with Header, Body, Footer sub-components.
 */

import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import { Surface } from '../Surface';

describe('Surface', () => {
  it('renders with default card variant classes', () => {
    render(<Surface data-testid="surface">Content</Surface>);
    const el = screen.getByTestId('surface');
    expect(el).toBeDefined();
    expect(el.className).toContain('border');
    expect(el.className).toContain('transition-all');
    expect(el.className).toContain('bg-[var(--surface-bg)]');
    expect(el.className).toContain('rounded-xl');
  });

  it('applies hover classes when hover prop is true', () => {
    render(
      <Surface hover data-testid="surface">
        Hoverable
      </Surface>
    );
    const el = screen.getByTestId('surface');
    expect(el.className).toContain('hover:bg-[var(--surface-bg-hover)]');
    expect(el.className).toContain('hover:-translate-y-0.5');
  });

  it('does not include hover classes when hover is false', () => {
    render(<Surface data-testid="surface">Static</Surface>);
    const el = screen.getByTestId('surface');
    expect(el.className).not.toContain('hover:-translate-y-0.5');
  });

  it('merges custom className', () => {
    render(
      <Surface className="my-custom" data-testid="surface">
        Styled
      </Surface>
    );
    expect(screen.getByTestId('surface').className).toContain('my-custom');
  });

  it('forwards standard div props', () => {
    render(
      <Surface data-testid="surface" id="test-surface">
        Props
      </Surface>
    );
    expect(screen.getByTestId('surface').id).toBe('test-surface');
  });
});

describe('Surface.Header', () => {
  it('renders with padding and bottom border', () => {
    render(<Surface.Header data-testid="header">Title</Surface.Header>);
    const el = screen.getByTestId('header');
    expect(el.textContent).toBe('Title');
    expect(el.className).toContain('px-4');
    expect(el.className).toContain('py-3');
    expect(el.className).toContain('border-b');
  });

  it('merges custom className', () => {
    render(
      <Surface.Header data-testid="header" className="extra">
        Title
      </Surface.Header>
    );
    expect(screen.getByTestId('header').className).toContain('extra');
  });
});

describe('Surface.Body', () => {
  it('renders with padding', () => {
    render(<Surface.Body data-testid="body">Content</Surface.Body>);
    const el = screen.getByTestId('body');
    expect(el.textContent).toBe('Content');
    expect(el.className).toContain('px-4');
    expect(el.className).toContain('py-3');
  });
});

describe('Surface.Footer', () => {
  it('renders with padding and top border', () => {
    render(<Surface.Footer data-testid="footer">Actions</Surface.Footer>);
    const el = screen.getByTestId('footer');
    expect(el.textContent).toBe('Actions');
    expect(el.className).toContain('px-4');
    expect(el.className).toContain('py-3');
    expect(el.className).toContain('border-t');
  });
});

describe('Surface compound usage', () => {
  it('renders Header, Body, Footer together', () => {
    render(
      <Surface data-testid="surface">
        <Surface.Header data-testid="header">Title</Surface.Header>
        <Surface.Body data-testid="body">Content</Surface.Body>
        <Surface.Footer data-testid="footer">Actions</Surface.Footer>
      </Surface>
    );
    expect(screen.getByTestId('surface')).toBeDefined();
    expect(screen.getByTestId('header').textContent).toBe('Title');
    expect(screen.getByTestId('body').textContent).toBe('Content');
    expect(screen.getByTestId('footer').textContent).toBe('Actions');
  });
});
