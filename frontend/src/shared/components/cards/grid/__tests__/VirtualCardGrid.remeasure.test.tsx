/**
 * VirtualCardGrid keeps the MEASURED height of its rows when the estimate changes.
 *
 * The estimate describes an asset card. A shorter card (a collection) is corrected by
 * measuring each row. When the estimate changes (columns, card size, visible fields) the
 * grid resets the virtualizer, which forgets every measurement. Rows that are already
 * mounted and did not change size are never reported again, so unless the grid measures
 * them itself they fall back to the estimate: a gap of a card's height between rows.
 *
 * The real virtualizer runs here. jsdom lays nothing out, so element sizes are stubbed:
 * a row is ROW pixels high, everything else is a viewport tall enough to show every row.
 */

import { render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { CardConfigProvider } from '@/shared/components/cards';
import { VirtualCardGrid } from '../VirtualCardGrid';

const ROW = 37;
const VIEWPORT = 2000;
const ITEMS = Array.from({ length: 5 }, (_, index) => ({ id: `item-${index}` }));

function Grid({ fields, uniform }: { fields: string[]; uniform?: boolean }) {
  return (
    <CardConfigProvider
      screenContext="collections"
      sizeMode="fixed"
      fixedConfig={{ visibleFields: fields } as never}
    >
      <VirtualCardGrid
        items={ITEMS}
        aria-label="grid"
        renderCard={(item) => <div>{item.id}</div>}
        uniformRowHeight={uniform ? () => 200 : undefined}
      />
    </CardConfigProvider>
  );
}

function totalHeight(): number {
  const spacer = screen.getByRole('list').firstElementChild as HTMLElement;
  return Number.parseFloat(spacer.style.height);
}

describe('VirtualCardGrid row measurement', () => {
  beforeEach(() => {
    vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(function (
      this: HTMLElement
    ) {
      return this.hasAttribute('data-index') ? ROW : VIEWPORT;
    });
    vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockReturnValue(800);
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('sizes the rows by what they measure, not by the estimate', () => {
    render(<Grid fields={['a']} />);
    expect(screen.getAllByRole('listitem')).toHaveLength(ITEMS.length);
    expect(totalHeight()).toBe(ITEMS.length * ROW);
  });

  it('keeps the measured sizes when the estimate changes under mounted rows', () => {
    const { rerender } = render(<Grid fields={['a']} />);
    expect(totalHeight()).toBe(ITEMS.length * ROW);

    // More visible fields is a taller estimate. The rows themselves did not change.
    rerender(<Grid fields={['a', 'b', 'c', 'd']} />);
    expect(totalHeight()).toBe(ITEMS.length * ROW);
  });

  it('never measures a grid that states its row height', () => {
    const { rerender } = render(<Grid fields={['a']} uniform />);
    const stated = totalHeight();
    expect(stated).toBeGreaterThan(ITEMS.length * ROW);
    rerender(<Grid fields={['a', 'b', 'c', 'd']} uniform />);
    expect(totalHeight()).toBe(stated);
  });
});
