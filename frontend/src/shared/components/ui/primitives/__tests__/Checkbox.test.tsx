/**
 * Unit tests for Checkbox and CheckboxGroup RAC wrappers.
 *
 * Validates checkbox indicator rendering, checked/unchecked classes,
 * focus-visible ring, disabled state, and CheckboxGroup layout.
 */

import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Checkbox, CheckboxGroup } from '../Checkbox';

/** RAC Checkbox renders a <label> with className; the input[role=checkbox] is inside it. */
function getCheckboxLabel(name: string) {
  const input = screen.getByRole('checkbox', { name });
  return input.closest('label') ?? input.parentElement!;
}

/** The indicator is the second direct child span (first is the visually-hidden input wrapper). */
function getIndicator(label: Element) {
  const spans = label.querySelectorAll(':scope > span');
  return spans[1] as HTMLElement | undefined;
}

describe('Checkbox', () => {
  it('renders with a label', () => {
    render(<Checkbox>Accept terms</Checkbox>);
    expect(screen.getByRole('checkbox', { name: 'Accept terms' })).toBeDefined();
  });

  it('applies primary color classes when checked', () => {
    render(<Checkbox isSelected>Checked</Checkbox>);
    const label = getCheckboxLabel('Checked');
    const indicator = getIndicator(label);
    expect(indicator?.className).toContain('bg-[var(--color-primary)]');
  });

  it('applies surface border classes when unchecked', () => {
    render(<Checkbox>Unchecked</Checkbox>);
    const label = getCheckboxLabel('Unchecked');
    const indicator = getIndicator(label);
    expect(indicator?.className).toContain('border-[var(--surface-border)]');
  });

  it('renders checkmark SVG when selected', () => {
    render(<Checkbox isSelected>Checked</Checkbox>);
    const label = getCheckboxLabel('Checked');
    const svg = label.querySelector('svg');
    expect(svg).toBeDefined();
  });

  it('applies disabled styling on the label', () => {
    render(<Checkbox isDisabled>Disabled</Checkbox>);
    const label = getCheckboxLabel('Disabled');
    expect(label.className).toContain('opacity-50');
    expect(label.className).toContain('cursor-not-allowed');
  });

  it('fires onChange when clicked', async () => {
    const handler = vi.fn();
    const user = userEvent.setup();
    render(<Checkbox onChange={handler}>Click me</Checkbox>);
    await user.click(screen.getByRole('checkbox', { name: 'Click me' }));
    expect(handler).toHaveBeenCalledOnce();
  });

  it('does not fire onChange when disabled', async () => {
    const handler = vi.fn();
    const user = userEvent.setup();
    render(
      <Checkbox onChange={handler} isDisabled>
        Disabled
      </Checkbox>
    );
    await user.click(screen.getByRole('checkbox', { name: 'Disabled' }));
    expect(handler).not.toHaveBeenCalled();
  });

  it('merges additional className on the label', () => {
    render(<Checkbox className="custom-cb">Styled</Checkbox>);
    const label = getCheckboxLabel('Styled');
    expect(label.className).toContain('custom-cb');
  });

  // Mouse activation repair
  //
  // React Aria cancels the <label>'s default click behaviour, intending to toggle from
  // its own press handling. In a real browser that press does not fire for mouse
  // input, so nothing toggled: every checkbox in the app was dead to the mouse while
  // still working from the keyboard. The wrapper forwards the suppressed activation to
  // the hidden input, guarded so it only acts when the native path really was
  // suppressed.
  //
  // jsdom DOES perform the activation, so these cannot reproduce the browser bug —
  // that is exactly why it shipped. What they can pin is the risk the repair adds:
  // double-toggling wherever the native path still works.

  it('toggles exactly once per click on the indicator', async () => {
    const handler = vi.fn();
    const user = userEvent.setup();
    render(<Checkbox onChange={handler}>Once</Checkbox>);
    const indicator = getIndicator(getCheckboxLabel('Once'))!;
    // Click the visual box, which is what a user actually hits.
    await user.click(indicator);
    expect(handler).toHaveBeenCalledOnce();
    expect(handler).toHaveBeenCalledWith(true);
  });

  it('toggles exactly once per click on the text', async () => {
    const handler = vi.fn();
    const user = userEvent.setup();
    render(<Checkbox onChange={handler}>Label text</Checkbox>);
    await user.click(screen.getByText('Label text'));
    expect(handler).toHaveBeenCalledOnce();
  });

  it('toggles exactly once on keyboard Space, which never needed repair', async () => {
    const handler = vi.fn();
    const user = userEvent.setup();
    render(<Checkbox onChange={handler}>Key</Checkbox>);
    await user.tab();
    await user.keyboard(' ');
    expect(handler).toHaveBeenCalledOnce();
  });

  it('still reverses a controlled selection rather than sticking on', async () => {
    // A controlled checkbox must be able to go back off — a repair that forwarded
    // unconditionally would fire twice and appear stuck.
    const handler = vi.fn();
    const user = userEvent.setup();
    render(
      <Checkbox isSelected onChange={handler}>
        On
      </Checkbox>
    );
    await user.click(getIndicator(getCheckboxLabel('On'))!);
    expect(handler).toHaveBeenCalledOnce();
    expect(handler).toHaveBeenCalledWith(false);
  });
});

describe('CheckboxGroup', () => {
  it('renders children in a vertical layout', () => {
    render(
      <CheckboxGroup aria-label="Options">
        <Checkbox value="a">Option A</Checkbox>
        <Checkbox value="b">Option B</Checkbox>
      </CheckboxGroup>
    );
    const checkboxes = screen.getAllByRole('checkbox');
    expect(checkboxes).toHaveLength(2);
    const group = screen.getByRole('group');
    expect(group.className).toContain('flex');
    expect(group.className).toContain('flex-col');
    expect(group.className).toContain('gap-2');
  });

  it('renders optional label', () => {
    render(
      <CheckboxGroup label="Preferences">
        <Checkbox value="a">Option A</Checkbox>
      </CheckboxGroup>
    );
    expect(screen.getByText('Preferences')).toBeDefined();
  });
});
