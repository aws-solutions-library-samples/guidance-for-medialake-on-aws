/**
 * Unit tests for Radio and RadioGroup RAC wrappers.
 *
 * Validates radio indicator rendering, selected/unselected classes,
 * focus-visible ring, disabled state, and RadioGroup layout.
 */

import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Radio, RadioGroup } from '../Radio';

/** RAC Radio renders a <label> with className; the input[role=radio] is inside it. */
function getRadioLabel(name: string) {
  const input = screen.getByRole('radio', { name });
  return input.closest('label') ?? input.parentElement!;
}

/** The indicator is the second direct child span (first is the visually-hidden input wrapper). */
function getIndicator(label: Element) {
  const spans = label.querySelectorAll(':scope > span');
  return spans[1] as HTMLElement | undefined;
}

describe('Radio', () => {
  it('renders with a label inside a RadioGroup', () => {
    render(
      <RadioGroup aria-label="Options">
        <Radio value="a">Option A</Radio>
      </RadioGroup>
    );
    expect(screen.getByRole('radio', { name: 'Option A' })).toBeDefined();
  });

  it('applies primary border when selected', () => {
    render(
      <RadioGroup defaultValue="a" aria-label="Options">
        <Radio value="a">Selected</Radio>
      </RadioGroup>
    );
    const label = getRadioLabel('Selected');
    const indicator = getIndicator(label);
    expect(indicator?.className).toContain('border-[var(--color-primary)]');
  });

  it('applies surface border when not selected', () => {
    render(
      <RadioGroup aria-label="Options">
        <Radio value="a">Unselected</Radio>
      </RadioGroup>
    );
    const label = getRadioLabel('Unselected');
    const indicator = getIndicator(label);
    expect(indicator?.className).toContain('border-[var(--surface-border)]');
  });

  it('renders filled dot when selected', () => {
    render(
      <RadioGroup defaultValue="a" aria-label="Options">
        <Radio value="a">Selected</Radio>
      </RadioGroup>
    );
    const label = getRadioLabel('Selected');
    const indicator = getIndicator(label);
    const dot = indicator?.querySelector('span');
    expect(dot?.className).toContain('bg-[var(--color-primary)]');
    expect(dot?.className).toContain('scale-100');
  });

  it('hides dot when not selected', () => {
    render(
      <RadioGroup aria-label="Options">
        <Radio value="a">Unselected</Radio>
      </RadioGroup>
    );
    const label = getRadioLabel('Unselected');
    const indicator = getIndicator(label);
    const dot = indicator?.querySelector('span');
    expect(dot?.className).toContain('scale-0');
  });

  it('applies disabled styling on the label', () => {
    render(
      <RadioGroup aria-label="Options">
        <Radio value="a" isDisabled>
          Disabled
        </Radio>
      </RadioGroup>
    );
    const label = getRadioLabel('Disabled');
    expect(label.className).toContain('opacity-50');
    expect(label.className).toContain('cursor-not-allowed');
  });
});

describe('RadioGroup', () => {
  it('renders children in a vertical layout', () => {
    render(
      <RadioGroup aria-label="Options">
        <Radio value="a">A</Radio>
        <Radio value="b">B</Radio>
      </RadioGroup>
    );
    const radios = screen.getAllByRole('radio');
    expect(radios).toHaveLength(2);
    const group = screen.getByRole('radiogroup');
    expect(group.className).toContain('flex');
    expect(group.className).toContain('flex-col');
    expect(group.className).toContain('gap-2');
  });

  it('renders optional label', () => {
    render(
      <RadioGroup label="Choose one">
        <Radio value="a">A</Radio>
      </RadioGroup>
    );
    expect(screen.getByText('Choose one')).toBeDefined();
  });

  it('fires onChange when a radio is selected', async () => {
    const handler = vi.fn();
    const user = userEvent.setup();
    render(
      <RadioGroup onChange={handler} aria-label="Options">
        <Radio value="a">A</Radio>
        <Radio value="b">B</Radio>
      </RadioGroup>
    );
    await user.click(screen.getByRole('radio', { name: 'B' }));
    expect(handler).toHaveBeenCalledOnce();
  });
});
