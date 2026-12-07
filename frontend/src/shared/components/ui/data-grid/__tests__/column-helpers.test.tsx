import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import {
  alignClass,
  createDataGridColumnHelper,
  renderDateCell,
  tableMinWidth,
} from '../utils/column-helpers';

interface Row {
  id: string;
  name: string;
}

describe('column-helpers', () => {
  it('alignClass maps alignment to a text class', () => {
    expect(alignClass('right')).toBe('text-right');
    expect(alignClass('center')).toBe('text-center');
    expect(alignClass(undefined)).toBe('text-left');
  });

  it('createDataGridColumnHelper builds a typed accessor column', () => {
    const col = createDataGridColumnHelper<Row>();
    const def = col.accessor('name', { id: 'name', header: 'Name' });
    expect(def.id).toBe('name');
  });
});

describe('renderDateCell', () => {
  it('shows a short date and hides the exact moment in the title', () => {
    render(<div data-testid="cell">{renderDateCell('2026-08-22T20:28:46Z')}</div>);
    const cell = screen.getByTestId('cell').firstElementChild!;

    // Short on screen...
    expect(cell.textContent).toMatch(/Aug 2[23], 2026/);
    // ...exact on hover: seconds, and a named timezone. Every timestamp on the wire
    // is UTC, so without the zone a near-midnight date is ambiguous.
    const title = cell.getAttribute('title') ?? '';
    expect(title).toMatch(/\d{1,2}:\d{2}:\d{2}/);
    expect(title.length).toBeGreaterThan(cell.textContent!.length);
  });

  it('never wraps, because a wrapped date reads as a defect', () => {
    render(<div data-testid="cell">{renderDateCell('2026-08-22T20:28:46Z')}</div>);
    expect(screen.getByTestId('cell').firstElementChild).toHaveClass('whitespace-nowrap');
  });

  it('renders an em dash with no tooltip when there is no date', () => {
    render(<div data-testid="cell">{renderDateCell(null)}</div>);
    const cell = screen.getByTestId('cell').firstElementChild!;
    expect(cell.textContent).toBe('—');
    expect(cell).not.toHaveAttribute('title');
  });

  it('lets the caller set the font size, which differs between grids', () => {
    render(<div data-testid="cell">{renderDateCell('2026-08-22T20:28:46Z', 'text-xs')}</div>);
    expect(screen.getByTestId('cell').firstElementChild).toHaveClass('text-xs');
  });
});

describe('tableMinWidth', () => {
  it('is undefined when no column declares a minmax minimum (layout unchanged)', () => {
    expect(tableMinWidth([undefined, 110, 'minmax(0, 1fr)', '20%'])).toBeUndefined();
  });

  it('sums sized columns and minmax minimums so the table overflows instead of collapsing', () => {
    expect(tableMinWidth(['minmax(14rem, 1.8fr)', 110, 116, undefined, '8rem', '10%'])).toBe(
      'calc(14rem + 110px + 116px + 8rem)'
    );
  });
});
