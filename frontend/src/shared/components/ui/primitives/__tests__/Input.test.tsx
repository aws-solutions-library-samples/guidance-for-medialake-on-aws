/**
 * Unit tests for Input, TextArea, and TextField RAC wrappers.
 *
 * Validates label rendering, surface class application, size variants,
 * textarea rendering, and error state styling.
 */

import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import { Input, TextArea, TextField } from '../Input';

describe('Input', () => {
  it('renders input with label', () => {
    render(<Input label="Email" />);
    expect(screen.getByText('Email')).toBeDefined();
    expect(screen.getByRole('textbox')).toBeDefined();
  });

  it('renders input without label when label is omitted', () => {
    render(<Input placeholder="Type here" />);
    expect(screen.getByRole('textbox')).toBeDefined();
    expect(screen.queryByText('Email')).toBeNull();
  });

  it('applies input surface classes', () => {
    render(<Input label="Name" />);
    const input = screen.getByRole('textbox');
    // surfaceClasses('input') includes these key classes
    expect(input.className).toContain('bg-[var(--input-bg,var(--surface-bg))]');
    expect(input.className).toContain('border-[var(--input-border,var(--surface-border))]');
  });

  it('applies sm size classes', () => {
    render(<Input label="Small" size="sm" />);
    const input = screen.getByRole('textbox');
    expect(input.className).toContain('px-2.5');
    expect(input.className).toContain('py-1.5');
  });

  it('applies md size classes by default', () => {
    render(<Input label="Medium" />);
    const input = screen.getByRole('textbox');
    expect(input.className).toContain('px-3');
    expect(input.className).toContain('py-2');
  });

  it('applies lg size classes', () => {
    render(<Input label="Large" size="lg" />);
    const input = screen.getByRole('textbox');
    expect(input.className).toContain('px-4');
    expect(input.className).toContain('py-2.5');
    expect(input.className).toContain('text-base');
  });

  it('shows error state styling when invalid', () => {
    render(<Input label="Email" isInvalid />);
    const input = screen.getByRole('textbox');
    expect(input.className).toContain('border-danger');
  });

  it('includes focus-visible ring classes', () => {
    render(<Input label="Focus" />);
    const input = screen.getByRole('textbox');
    expect(input.className).toContain('focus-visible:ring-2');
    expect(input.className).toContain('focus-visible:outline-none');
  });

  it('includes disabled styling classes', () => {
    render(<Input label="Disabled" />);
    const input = screen.getByRole('textbox');
    expect(input.className).toContain('disabled:opacity-50');
    expect(input.className).toContain('disabled:cursor-not-allowed');
  });

  it('passes placeholder to the input element', () => {
    render(<Input placeholder="Enter email" />);
    const input = screen.getByRole('textbox');
    expect(input.getAttribute('placeholder')).toBe('Enter email');
  });

  it('puts data-testid on the rendered <input>, not the wrapper', () => {
    render(<Input label="Query" data-testid="search-input" />);
    const node = screen.getByTestId('search-input');
    expect(node.tagName.toLowerCase()).toBe('input');
  });

  it('forwards arbitrary data-* attributes to the rendered <input>', () => {
    render(<Input data-analytics-id="q1" placeholder="p" />);
    const input = screen.getByRole('textbox');
    expect(input.getAttribute('data-analytics-id')).toBe('q1');
  });

  it('forwards aria-describedby to the rendered <input>', () => {
    render(
      <>
        <Input label="Amount" aria-describedby="amount-hint" />
        <span id="amount-hint">Dollars only</span>
      </>
    );
    const input = screen.getByRole('textbox');
    expect(input.getAttribute('aria-describedby')).toBe('amount-hint');
  });

  it('puts data-testid on the <input> in the TextField composition path too', () => {
    render(
      <TextField type="password" defaultValue="secret">
        <Input placeholder="Enter password" data-testid="pw-input" />
      </TextField>
    );
    const node = screen.getByTestId('pw-input');
    expect(node.tagName.toLowerCase()).toBe('input');
    expect((node as HTMLInputElement).value).toBe('secret');
  });
});

describe('TextArea', () => {
  it('renders textarea with label', () => {
    render(<TextArea label="Description" />);
    expect(screen.getByText('Description')).toBeDefined();
    expect(screen.getByRole('textbox')).toBeDefined();
  });

  it('renders a textarea element', () => {
    render(<TextArea label="Notes" />);
    const textarea = screen.getByRole('textbox');
    expect(textarea.tagName.toLowerCase()).toBe('textarea');
  });

  it('applies input surface classes', () => {
    render(<TextArea label="Bio" />);
    const textarea = screen.getByRole('textbox');
    expect(textarea.className).toContain('bg-[var(--input-bg,var(--surface-bg))]');
  });

  it('applies size classes', () => {
    render(<TextArea label="Large" size="lg" />);
    const textarea = screen.getByRole('textbox');
    expect(textarea.className).toContain('px-4');
    expect(textarea.className).toContain('text-base');
  });

  it('shows error state styling when invalid', () => {
    render(<TextArea label="Comment" isInvalid />);
    const textarea = screen.getByRole('textbox');
    expect(textarea.className).toContain('border-danger');
  });

  it('includes resize-y class', () => {
    render(<TextArea label="Resize" />);
    const textarea = screen.getByRole('textbox');
    expect(textarea.className).toContain('resize-y');
  });
});

describe('TextField', () => {
  it('renders as a flex column container', () => {
    const { container } = render(
      <TextField>
        <input />
      </TextField>
    );
    const wrapper = container.firstElementChild;
    expect(wrapper).toBeDefined();
    expect(wrapper!.className).toContain('flex');
    expect(wrapper!.className).toContain('flex-col');
  });

  it('accepts custom className', () => {
    const { container } = render(
      <TextField className="custom-field">
        <input />
      </TextField>
    );
    const wrapper = container.firstElementChild;
    expect(wrapper!.className).toContain('custom-field');
  });
});
