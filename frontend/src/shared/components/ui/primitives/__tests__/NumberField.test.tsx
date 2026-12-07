/**
 * NumberField and Stepper: unit announced as a description, keyboard stepping,
 * bounds, and the Stepper's buttons disabling at the bounds.
 */

import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { NumberField, Stepper } from '../NumberField';

describe('NumberField', () => {
  it('shows the unit and wires it into the input description', () => {
    render(<NumberField label="Timeout" unit="s" defaultValue={30} />);
    const input = screen.getByRole('textbox', { name: 'Timeout' });
    expect(input.getAttribute('aria-describedby')).toBeTruthy();
    const describedBy = input.getAttribute('aria-describedby')!.split(' ');
    const texts = describedBy.map((id) => document.getElementById(id)?.textContent);
    expect(texts).toContain('s');
  });

  it('steps with the arrow keys and stops at the maximum', async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(<NumberField label="Timeout" defaultValue={899} maxValue={900} onChange={onChange} />);
    const input = screen.getByRole('textbox', { name: 'Timeout' });
    await user.click(input);
    await user.keyboard('{ArrowUp}');
    expect((input as HTMLInputElement).value).toBe('900');
    await user.keyboard('{ArrowUp}');
    expect((input as HTMLInputElement).value).toBe('900');
    expect(onChange).toHaveBeenLastCalledWith(900);
  });

  it('marks the field invalid and shows the error', () => {
    render(
      <NumberField
        label="Timeout"
        defaultValue={901}
        errorMessage="Lambda steps stop at 900 s (15 min)"
      />
    );
    const input = screen.getByRole('textbox', { name: 'Timeout' });
    expect(input.getAttribute('aria-invalid')).toBe('true');
    expect(screen.getByText('Lambda steps stop at 900 s (15 min)')).toBeDefined();
  });
});

describe('Stepper', () => {
  it('increments and decrements with its buttons', async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(
      <Stepper label="Retries" defaultValue={2} minValue={0} maxValue={5} onChange={onChange} />
    );
    const buttons = screen.getAllByRole('button');
    expect(buttons).toHaveLength(2);
    const [decrement, increment] = buttons;
    await user.click(increment);
    expect(onChange).toHaveBeenLastCalledWith(3);
    await user.click(decrement);
    await user.click(decrement);
    expect(onChange).toHaveBeenLastCalledWith(1);
  });

  it('disables decrement at the minimum and increment at the maximum', () => {
    const { rerender } = render(
      <Stepper label="Retries" value={0} minValue={0} maxValue={5} onChange={() => {}} />
    );
    const [decrement] = screen.getAllByRole('button');
    let increment = screen.getAllByRole('button')[1];
    expect(
      decrement.hasAttribute('disabled') || decrement.getAttribute('aria-disabled') === 'true'
    ).toBe(true);
    expect(increment.hasAttribute('disabled')).toBe(false);

    rerender(<Stepper label="Retries" value={5} minValue={0} maxValue={5} onChange={() => {}} />);
    increment = screen.getAllByRole('button')[1];
    expect(
      increment.hasAttribute('disabled') || increment.getAttribute('aria-disabled') === 'true'
    ).toBe(true);
  });

  it('gives its buttons accessible names', () => {
    render(<Stepper label="Retries" defaultValue={2} minValue={0} maxValue={5} />);
    for (const button of screen.getAllByRole('button')) {
      expect(button.getAttribute('aria-label')).toBeTruthy();
    }
  });
});
