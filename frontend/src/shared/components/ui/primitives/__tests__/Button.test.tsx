/**
 * Unit tests for Button and ButtonGroup RAC wrappers.
 *
 * Validates variant/size class application, focus-visible ring,
 * disabled state, and ButtonGroup layout.
 */

import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Button, ButtonGroup } from '../Button';

describe('Button', () => {
  it('renders with default variant and size', () => {
    render(<Button>Click me</Button>);
    const btn = screen.getByRole('button', { name: 'Click me' });
    expect(btn).toBeDefined();
    expect(btn.className).toContain('px-4');
    expect(btn.className).toContain('py-2');
    expect(btn.className).toContain('bg-[var(--surface-bg)]');
  });

  it('applies primary variant classes', () => {
    render(<Button variant="primary">Save</Button>);
    const btn = screen.getByRole('button', { name: 'Save' });
    expect(btn.className).toContain('bg-[var(--color-primary)]');
    expect(btn.className).toContain('text-text-on-primary');
  });

  it('applies danger variant classes', () => {
    render(<Button variant="danger">Delete</Button>);
    const btn = screen.getByRole('button', { name: 'Delete' });
    expect(btn.className).toContain('bg-danger');
    expect(btn.className).toContain('text-[var(--color-text-on-danger,#ffffff)]');
    expect(btn.className).toContain('hover:bg-[var(--color-danger-hover,var(--color-danger))]');
  });

  it('applies solid derived hover fill (no opacity hover) for primary variant', () => {
    render(<Button variant="primary">Save</Button>);
    const btn = screen.getByRole('button', { name: 'Save' });
    expect(btn.className).toContain('hover:bg-[var(--color-primary-hover,var(--color-primary))]');
    expect(btn.className).not.toContain('hover:opacity-90');
  });

  it('applies tonal secondary variant classes', () => {
    render(<Button variant="secondary">More</Button>);
    const btn = screen.getByRole('button', { name: 'More' });
    expect(btn.className).toContain('bg-[var(--color-primary-subtle,var(--color-primary))]');
    expect(btn.className).toContain('text-[var(--color-primary-text,var(--color-primary))]');
  });

  it('applies ghost variant classes', () => {
    render(<Button variant="ghost">Cancel</Button>);
    const btn = screen.getByRole('button', { name: 'Cancel' });
    expect(btn.className).toContain('bg-transparent');
  });

  it('applies sm size classes', () => {
    render(<Button size="sm">Small</Button>);
    const btn = screen.getByRole('button', { name: 'Small' });
    expect(btn.className).toContain('px-3');
    expect(btn.className).toContain('py-1.5');
  });

  it('applies lg size classes', () => {
    render(<Button size="lg">Large</Button>);
    const btn = screen.getByRole('button', { name: 'Large' });
    expect(btn.className).toContain('px-6');
    expect(btn.className).toContain('py-3');
    expect(btn.className).toContain('text-base');
  });

  it('includes focus-visible ring classes', () => {
    render(<Button>Focus</Button>);
    const btn = screen.getByRole('button', { name: 'Focus' });
    expect(btn.className).toContain('focus-visible:ring-2');
    expect(btn.className).toContain('focus-visible:outline-none');
  });

  it('includes disabled styling classes', () => {
    render(<Button>Disabled</Button>);
    const btn = screen.getByRole('button', { name: 'Disabled' });
    expect(btn.className).toContain('disabled:opacity-50');
    expect(btn.className).toContain('disabled:cursor-not-allowed');
  });

  it('fires onPress when clicked', async () => {
    const handler = vi.fn();
    const user = userEvent.setup();
    render(<Button onPress={handler}>Press</Button>);
    await user.click(screen.getByRole('button', { name: 'Press' }));
    expect(handler).toHaveBeenCalledOnce();
  });

  it('does not fire onPress when disabled', async () => {
    const handler = vi.fn();
    const user = userEvent.setup();
    render(
      <Button onPress={handler} isDisabled>
        Disabled
      </Button>
    );
    await user.click(screen.getByRole('button', { name: 'Disabled' }));
    expect(handler).not.toHaveBeenCalled();
  });

  it('merges additional className string', () => {
    render(<Button className="custom-class">Styled</Button>);
    const btn = screen.getByRole('button', { name: 'Styled' });
    expect(btn.className).toContain('custom-class');
  });

  it('lets a caller className win over conflicting size-map utilities', () => {
    render(
      <Button size="sm" className="size-7 min-w-0 p-0">
        <span>×</span>
      </Button>
    );
    const btn = screen.getByRole('button');
    // Caller override applies…
    expect(btn.className).toContain('size-7');
    expect(btn.className).toContain('p-0');
    // …and the conflicting size-map padding is removed, not just outranked.
    expect(btn.className).not.toContain('px-3');
    expect(btn.className).not.toContain('py-1.5');
  });

  it('keeps non-conflicting size-map utilities when caller overrides others', () => {
    render(
      <Button size="md" className="px-2">
        Tight
      </Button>
    );
    const btn = screen.getByRole('button', { name: 'Tight' });
    expect(btn.className).toContain('px-2');
    expect(btn.className).not.toContain('px-4');
    // py from the size map survives — only the conflicting axis is replaced.
    expect(btn.className).toContain('py-2');
  });

  it('resolves conflicts for the unstyled variant className too', () => {
    render(
      <Button variant="unstyled" className="focus-visible:ring-0">
        Bare
      </Button>
    );
    const btn = screen.getByRole('button', { name: 'Bare' });
    expect(btn.className).toContain('focus-visible:ring-0');
    expect(btn.className).not.toContain('focus-visible:ring-2');
  });
});

describe('ButtonGroup', () => {
  it('renders children in a flex container', () => {
    render(
      <ButtonGroup>
        <Button>A</Button>
        <Button>B</Button>
      </ButtonGroup>
    );
    const buttons = screen.getAllByRole('button');
    expect(buttons).toHaveLength(2);
    const container = buttons[0].parentElement;
    expect(container?.className).toContain('flex');
    expect(container?.className).toContain('items-center');
    expect(container?.className).toContain('gap-2');
  });

  it('accepts custom className', () => {
    render(
      <ButtonGroup className="my-group">
        <Button>A</Button>
      </ButtonGroup>
    );
    const btn = screen.getByRole('button');
    expect(btn.parentElement?.className).toContain('my-group');
  });
});
