/**
 * Unit tests for Select and SelectItem RAC wrappers.
 *
 * Validates rendering, label, placeholder, selection change,
 * surface styling, and SelectItem states.
 */

import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Select, SelectItem } from '../Select';

// Helpers

interface Fruit {
  id: string;
  name: string;
}

const fruits: Fruit[] = [
  { id: 'apple', name: 'Apple' },
  { id: 'banana', name: 'Banana' },
  { id: 'cherry', name: 'Cherry' },
];

function renderSelect(props: Partial<Parameters<typeof Select<Fruit>>[0]> = {}) {
  return render(
    <Select<Fruit> items={fruits} label="Fruit" placeholder="Pick a fruit" {...props}>
      {(item) => (
        <SelectItem id={item.id} textValue={item.name}>
          {item.name}
        </SelectItem>
      )}
    </Select>
  );
}

// Select

describe('Select', () => {
  it('renders with a label', () => {
    renderSelect();
    expect(screen.getByText('Fruit')).toBeDefined();
  });

  it('renders the trigger button', () => {
    renderSelect();
    const trigger = screen.getByRole('button');
    expect(trigger).toBeDefined();
  });

  it('shows placeholder text when no selection', () => {
    renderSelect();
    expect(screen.getByText('Pick a fruit')).toBeDefined();
  });

  it('renders without label when label prop is omitted', () => {
    renderSelect({ label: undefined });
    expect(screen.queryByText('Fruit')).toBeNull();
  });

  it('applies input surface classes to the trigger', () => {
    renderSelect();
    const trigger = screen.getByRole('button');
    // surfaceClasses('input') includes input-specific bg
    expect(trigger.className).toContain('bg-[var(--input-bg,var(--surface-bg))]');
  });

  it('includes focus-visible ring classes on trigger', () => {
    renderSelect();
    const trigger = screen.getByRole('button');
    expect(trigger.className).toContain('focus-visible:ring-2');
    expect(trigger.className).toContain('focus-visible:outline-none');
  });

  it('opens the listbox when trigger is clicked', async () => {
    const user = userEvent.setup();
    renderSelect();
    await user.click(screen.getByRole('button'));
    expect(screen.getByRole('listbox')).toBeDefined();
  });

  it('shows all items when opened', async () => {
    const user = userEvent.setup();
    renderSelect();
    await user.click(screen.getByRole('button'));
    const options = screen.getAllByRole('option');
    expect(options).toHaveLength(3);
  });

  it('calls onSelectionChange when an item is selected', async () => {
    const handler = vi.fn();
    const user = userEvent.setup();
    renderSelect({ onSelectionChange: handler });
    await user.click(screen.getByRole('button'));
    const options = screen.getAllByRole('option');
    // Click the second option (Banana)
    await user.click(options[1]);
    expect(handler).toHaveBeenCalledWith('banana');
  });

  it('displays selected item text after selection', async () => {
    render(
      <Select<Fruit> items={fruits} label="Fruit" placeholder="Pick a fruit" selectedKey="cherry">
        {(item) => (
          <SelectItem id={item.id} textValue={item.name}>
            {item.name}
          </SelectItem>
        )}
      </Select>
    );
    // With selectedKey set, the selected text should show
    const trigger = screen.getByRole('button');
    expect(trigger.textContent).toContain('Cherry');
  });

  it('applies dropdown surface classes to the popover', async () => {
    const user = userEvent.setup();
    renderSelect();
    await user.click(screen.getByRole('button'));
    const listbox = screen.getByRole('listbox');
    const popover = listbox.parentElement;
    // surfaceClasses('dropdown') includes shadow
    expect(popover?.className).toContain(
      'shadow-[var(--surface-inner-shadow),var(--surface-bottom-shadow),0_8px_32px_var(--surface-shadow)]'
    );
  });

  it('merges custom className onto the wrapper', () => {
    renderSelect({ className: 'my-select' });
    const trigger = screen.getByRole('button');
    // The wrapper div gets the className
    const wrapper = trigger.closest('.my-select');
    expect(wrapper).toBeDefined();
  });

  it('closes the popover when Escape is pressed', async () => {
    const user = userEvent.setup();
    renderSelect();
    await user.click(screen.getByRole('button'));
    expect(screen.getByRole('listbox')).toBeDefined();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('listbox')).toBeNull();
  });

  // Test / aria hooks land on the CONTROL, not the RAC wrapper
  //
  // The wrapper is a plain layout div a user never operates. When `data-testid`
  // landed there, `getByTestId(...)` resolved a node that cannot be clicked or
  // focused, so tests silently asserted against the wrong element — the same
  // defect already fixed for Input/TextField.

  it('forwards data-testid to the trigger button, not the wrapper', () => {
    renderSelect({ 'data-testid': 'fruit-select' });
    const node = screen.getByTestId('fruit-select');
    expect(node.tagName).toBe('BUTTON');
    expect(node).toBe(screen.getByRole('button'));
  });

  it('forwards aria-describedby to the trigger button so it is announced', () => {
    render(
      <>
        <p id="fruit-help">Choose your favourite.</p>
        <Select<Fruit> items={fruits} label="Fruit" aria-describedby="fruit-help">
          {(item) => (
            <SelectItem id={item.id} textValue={item.name}>
              {item.name}
            </SelectItem>
          )}
        </Select>
      </>
    );
    expect(screen.getByRole('button').getAttribute('aria-describedby')).toContain('fruit-help');
  });

  it('keeps arbitrary data-* attributes off the wrapper element', () => {
    renderSelect({ 'data-testid': 'fruit-select' });
    const trigger = screen.getByTestId('fruit-select');
    const wrapper = trigger.parentElement;
    expect(wrapper?.getAttribute('data-testid')).toBeNull();
  });
});

// Clear affordance
//
// RAC's `useSelectState` runs with `disallowEmptySelection`, so the control could
// not be returned to "no selection" at all: there was no clear item and no clear
// gesture. That is right for a required closed choice and wrong for every optional
// key in a contract — absent is a different document from any offered value, and
// absent is what lets a registry or schema default answer.
//
// Every consumer with an optional value had to reinvent this. The view-builder
// inspector had already hand-rolled it.

describe('Select clear affordance', () => {
  const clearAction = { label: 'Clear fruit', testId: 'fruit-clear' };

  it('is absent unless asked for', () => {
    renderSelect({ selectedKey: 'apple' });
    expect(screen.queryByTestId('fruit-clear')).toBeNull();
    expect(screen.getAllByRole('button')).toHaveLength(1);
  });

  it('is absent while there is nothing to clear', () => {
    // A clear button on an empty select is a control that does nothing, and it
    // would still be announced as an available action.
    renderSelect({ selectedKey: null, clearAction });
    expect(screen.queryByTestId('fruit-clear')).toBeNull();
  });

  it('appears once a selection exists', () => {
    renderSelect({ selectedKey: 'apple', clearAction });
    expect(screen.getByTestId('fruit-clear')).toBeInTheDocument();
  });

  it('emits null so the consumer can clear its own state', async () => {
    const onSelectionChange = vi.fn();
    const user = userEvent.setup();
    renderSelect({ selectedKey: 'apple', clearAction, onSelectionChange });

    await user.click(screen.getByTestId('fruit-clear'));

    expect(onSelectionChange).toHaveBeenCalledWith(null);
  });

  it('carries an accessible name, since an unnamed control is not one', () => {
    renderSelect({ selectedKey: 'apple', clearAction });
    // The label is the caller's — a shared primitive cannot reach into a
    // feature's i18n namespace to invent copy.
    expect(screen.getByRole('button', { name: 'Clear fruit' })).toBeInTheDocument();
  });

  it('does NOT open the popover, and leaves neighbouring controls clickable', async () => {
    // Regression. Rendered inside `RACSelect`, a RAC `Button` is wired through the
    // select's context and becomes a second TRIGGER: pressing clear also opened the
    // popover, whose overlay then swallowed the next click anywhere on the page.
    // A neighbouring select's clear button stopped responding entirely.
    const first = vi.fn();
    const second = vi.fn();
    const user = userEvent.setup();
    render(
      <>
        <Select<Fruit>
          items={fruits}
          label="First"
          selectedKey="apple"
          onSelectionChange={first}
          clearAction={{ label: 'Clear first', testId: 'first-clear' }}
        >
          {(item) => (
            <SelectItem id={item.id} textValue={item.name}>
              {item.name}
            </SelectItem>
          )}
        </Select>
        <Select<Fruit>
          items={fruits}
          label="Second"
          selectedKey="banana"
          onSelectionChange={second}
          clearAction={{ label: 'Clear second', testId: 'second-clear' }}
        >
          {(item) => (
            <SelectItem id={item.id} textValue={item.name}>
              {item.name}
            </SelectItem>
          )}
        </Select>
      </>
    );

    await user.click(screen.getByTestId('first-clear'));
    expect(first).toHaveBeenCalledWith(null);
    // No listbox was opened by clearing.
    expect(screen.queryByRole('listbox')).toBeNull();

    // The second control is still reachable — this is the assertion that failed
    // while the clear button lived inside `RACSelect`.
    await user.click(screen.getByTestId('second-clear'));
    expect(second).toHaveBeenCalledWith(null);
  });

  it('is hidden while the control is disabled', () => {
    // A disabled control must not offer an enabled way to mutate its value.
    renderSelect({ selectedKey: 'apple', clearAction, isDisabled: true });
    expect(screen.queryByTestId('fruit-clear')).toBeNull();
  });

  it('still forwards the trigger data-testid to the trigger', () => {
    renderSelect({ selectedKey: 'apple', clearAction, 'data-testid': 'fruit-select' });
    expect(screen.getByTestId('fruit-select').tagName).toBe('BUTTON');
    // Two distinct handles, so a test can address either control unambiguously.
    expect(screen.getByTestId('fruit-clear')).not.toBe(screen.getByTestId('fruit-select'));
  });

  it('leaves the trigger able to open the listbox', async () => {
    const user = userEvent.setup();
    renderSelect({ selectedKey: 'apple', clearAction, 'data-testid': 'fruit-select' });
    await user.click(screen.getByTestId('fruit-select'));
    expect(screen.getByRole('listbox')).toBeInTheDocument();
  });
});

// SelectItem

describe('SelectItem', () => {
  it('renders item text inside the listbox', async () => {
    const user = userEvent.setup();
    renderSelect();
    await user.click(screen.getByRole('button'));
    const options = screen.getAllByRole('option');
    expect(options).toHaveLength(3);
    expect(options[0].textContent).toContain('Apple');
    expect(options[1].textContent).toContain('Banana');
    expect(options[2].textContent).toContain('Cherry');
  });

  it('applies base item classes', async () => {
    const user = userEvent.setup();
    renderSelect();
    await user.click(screen.getByRole('button'));
    const option = screen.getAllByRole('option')[0];
    expect(option.className).toContain('cursor-pointer');
    expect(option.className).toContain('text-sm');
    expect(option.className).toContain('rounded-lg');
  });
});
