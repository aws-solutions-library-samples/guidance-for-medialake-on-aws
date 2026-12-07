/**
 * The one toolbar every panel section uses.
 *
 * These pin the contract that made it worth extracting: the collapse/expand
 * controls are icon-only and the same size as the filter input, they sit to its
 * LEFT, the chip row always leads with "All", and selection is single-select with
 * exactly one chip active. Eight tabs had drifted apart on all four points.
 */

import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ALL_CHIP_ID, PanelSectionToolbar } from '../PanelSectionToolbar';

const CHIPS = [
  { id: 'identity', label: 'Identity' },
  { id: 'namespaces', label: 'Namespaces' },
];

const renderToolbar = (props: Partial<React.ComponentProps<typeof PanelSectionToolbar>> = {}) =>
  render(
    <PanelSectionToolbar
      query=""
      onQueryChange={() => {}}
      filterPlaceholder="Filter things…"
      {...props}
    />
  );

const chevrons = () => ({
  collapse: screen.queryByRole('button', { name: 'Collapse all' }),
  expand: screen.queryByRole('button', { name: 'Expand all' }),
});

describe('PanelSectionToolbar', () => {
  it('always renders a filter input, since every section must filter alike', async () => {
    const onQueryChange = vi.fn();
    renderToolbar({ onQueryChange });

    const input = screen.getByRole('textbox', { name: 'Filter things…' });
    await userEvent.type(input, 'a');

    expect(onQueryChange).toHaveBeenCalledWith('a');
  });

  it('sizes the chevrons to match the filter input and puts them first', () => {
    renderToolbar({ onCollapseAll: () => {}, onExpandAll: () => {} });
    const { collapse, expand } = chevrons();

    for (const btn of [collapse, expand]) {
      // Same HEIGHT as `Input size="sm"` resolves to, so the row lines up...
      expect(btn!.style.height).toBe('34px');
      // ...but narrower, because a bare glyph only needs a hit target and the
      // leftover width belongs to the input. 24px is the WCAG 2.5.8 minimum.
      expect(btn!.style.width).toBe('24px');
    }

    // To the LEFT of the input: document order inside the row.
    const row = collapse!.parentElement!;
    const order = Array.from(row.children);
    expect(order.indexOf(collapse!)).toBeLessThan(order.indexOf(expand!));
    expect(order.indexOf(expand!)).toBeLessThan(
      order.findIndex((el) => el.querySelector('input') != null || el.tagName === 'INPUT')
    );
  });

  it('renders the chevrons as bare glyphs, with no box of their own', () => {
    renderToolbar({ onCollapseAll: () => {}, onExpandAll: () => {} });

    for (const btn of [chevrons().collapse, chevrons().expand]) {
      // No border and no fill, hover included — it should read as a chevron
      // rather than as a button sitting next to the field.
      expect(btn!.className).toContain('border-transparent');
      expect(btn!.className).toContain('bg-transparent');
      expect(btn!.className).toContain('hover:bg-transparent');
      expect(btn!.className).not.toContain('border-border');
    }
  });

  it('renders the chevrons as icons with no text label', () => {
    renderToolbar({ onCollapseAll: () => {}, onExpandAll: () => {} });
    const { collapse, expand } = chevrons();

    // The old controls rendered the literal word "all" beside a glyph baked into
    // the translation string.
    for (const btn of [collapse, expand]) {
      expect(btn!.textContent).toBe('');
      expect(btn!.querySelector('svg')).not.toBeNull();
      expect(btn!.querySelector('svg')!.getAttribute('width')).toBe('18');
    }
  });

  it('omits the chevrons when a section has nothing collapsible', () => {
    renderToolbar();
    const { collapse, expand } = chevrons();

    expect(collapse).toBeNull();
    expect(expand).toBeNull();
  });

  it('prepends an All chip so it is present and first in every section', () => {
    renderToolbar({ chips: CHIPS, onChipChange: () => {} });
    const labels = screen.getAllByRole('button').map((b) => b.textContent);

    expect(labels).toEqual(['All', 'Identity', 'Namespaces']);
  });

  it('marks exactly one chip active, and reports it to assistive tech', () => {
    renderToolbar({ chips: CHIPS, onChipChange: () => {}, activeChip: 'identity' });
    const pressed = screen
      .getAllByRole('button')
      .filter((b) => b.getAttribute('aria-pressed') === 'true');

    expect(pressed).toHaveLength(1);
    expect(pressed[0]!.textContent).toBe('Identity');
  });

  it('treats All as the default selection when the caller passes none', () => {
    renderToolbar({ chips: CHIPS, onChipChange: () => {} });

    expect(screen.getByTestId(`panel-chip-${ALL_CHIP_ID}`)).toHaveAttribute('aria-pressed', 'true');
  });

  it('reports chip presses, including re-pressing the active one', async () => {
    const onChipChange = vi.fn();
    renderToolbar({ chips: CHIPS, onChipChange, activeChip: 'identity' });

    await userEvent.click(screen.getByTestId('panel-chip-namespaces'));
    expect(onChipChange).toHaveBeenCalledWith('namespaces');

    // A no-op for the caller, but it must not throw or clear the selection.
    await userEvent.click(screen.getByTestId('panel-chip-identity'));
    expect(onChipChange).toHaveBeenLastCalledWith('identity');
  });

  it('keeps chip geometry identical between active and inactive', () => {
    renderToolbar({ chips: CHIPS, onChipChange: () => {}, activeChip: 'identity' });
    const [all, identity] = [
      screen.getByTestId('panel-chip-all'),
      screen.getByTestId('panel-chip-identity'),
    ];

    // Only the fill changes on selection — the border is constant so the row
    // cannot reflow when the user switches chips.
    for (const chip of [all, identity]) {
      expect(chip.className).toContain('rounded-full');
      expect(chip.className).toContain('border-border');
      expect(chip.className).toContain('h-6');
    }
  });

  it('omits the chip row entirely when a section has no second dimension', () => {
    renderToolbar();

    expect(screen.queryByRole('group')).toBeNull();
    expect(screen.queryByTestId('panel-chip-all')).toBeNull();
  });

  it('fires the collapse and expand callbacks', async () => {
    const onCollapseAll = vi.fn();
    const onExpandAll = vi.fn();
    renderToolbar({ onCollapseAll, onExpandAll });

    await userEvent.click(chevrons().collapse!);
    await userEvent.click(chevrons().expand!);

    expect(onCollapseAll).toHaveBeenCalledOnce();
    expect(onExpandAll).toHaveBeenCalledOnce();
  });
});
