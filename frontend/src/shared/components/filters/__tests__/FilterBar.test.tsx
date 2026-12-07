/**
 * The standard labelled filter row.
 *
 * These pin the two decisions that make a captioned popover trigger work at all:
 * the caption must NOT be announced (the control already names itself, and a
 * `<label for>` cannot point at a button anyway), and the trigger must announce its
 * current value, because in this presentation the value is the only thing visible
 * inside the control.
 */

import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { FilterBar, FilterField } from '../FilterBar';
import { FilterMultiSelect } from '../FilterMultiSelect';
import { FilterTrigger } from '../FilterTrigger';

const options = [
  { value: 'failed', label: 'Failed' },
  { value: 'running', label: 'Running' },
];

describe('FilterField', () => {
  it('shows the caption but keeps it out of the accessibility tree', () => {
    render(
      <FilterField label="Status">
        <button type="button" aria-label="Status">
          All statuses
        </button>
      </FilterField>
    );
    // Visible for sighted users…
    expect(screen.getByText('Status')).toBeInTheDocument();
    // …but the control is the only thing that names the axis, so the caption must not
    // add a second announcement of it.
    expect(screen.getByText('Status')).toHaveAttribute('aria-hidden', 'true');
  });

  it('applies the configured width so bounded fields match across pages', () => {
    const { container } = render(
      <FilterBar>
        <FilterField label="Search" width="grow">
          <input aria-label="Search" />
        </FilterField>
        <FilterField label="Status" width="md">
          <input aria-label="Status" />
        </FilterField>
      </FilterBar>
    );
    const [grow, fixed] = Array.from(container.querySelectorAll('.flex-wrap > div'));
    expect(grow?.className).toContain('flex-1');
    expect(fixed?.className).toContain('w-48');
  });

  it('lays the row out on one line, aligned on the controls', () => {
    const { container } = render(
      <FilterBar>
        <FilterField label="Status">
          <input aria-label="Status" />
        </FilterField>
      </FilterBar>
    );
    // `items-end`, not `items-center`: an uncaptioned control must still line up with
    // captioned ones instead of floating half a line high.
    expect(container.firstElementChild?.className).toContain('items-end');
    expect(container.firstElementChild?.className).toContain('flex-wrap');
  });
});

describe('FilterTrigger presentations', () => {
  it('keeps the axis in the button by default', () => {
    render(<FilterTrigger label="Status" activeCount={0} />);
    expect(screen.getByRole('button', { name: 'Status' })).toBeInTheDocument();
  });

  it('shows the value and announces axis plus value as a field', () => {
    render(
      <FilterTrigger
        label="Status"
        activeCount={0}
        presentation="field"
        valueLabel="All statuses"
      />
    );
    // Matches how RAC's own Select announces ("Status, All Statuses, button") — the
    // value is the point of the control, so hiding it from the name would hide it from
    // anyone not reading the caption.
    expect(screen.getByRole('button', { name: 'Status, All statuses' })).toBeInTheDocument();
    expect(screen.getByText('All statuses')).toBeInTheDocument();
  });

  it('still carries the count in the name when narrowing', () => {
    render(
      <FilterTrigger label="Status" activeCount={2} presentation="field" valueLabel="2 selected" />
    );
    expect(screen.getByRole('button', { name: /Status, 2 selected/ })).toBeInTheDocument();
  });
});

describe('FilterMultiSelect value summary', () => {
  const renderIt = (value: string[]) =>
    render(
      <FilterMultiSelect
        presentation="field"
        label="Status"
        emptyValueLabel="All statuses"
        options={options}
        value={value}
        onChange={vi.fn()}
      />
    );

  it('uses the domain phrase for no narrowing', () => {
    renderIt([]);
    expect(screen.getByText('All statuses')).toBeInTheDocument();
  });

  it('names the single selection rather than counting it', () => {
    // "Failed" is more useful than "1 selected" and costs no more room.
    renderIt(['failed']);
    expect(screen.getByText('Failed')).toBeInTheDocument();
  });

  it('falls back to a count once the labels stop fitting', () => {
    renderIt(['failed', 'running']);
    expect(screen.getByText('2 selected')).toBeInTheDocument();
  });
});
