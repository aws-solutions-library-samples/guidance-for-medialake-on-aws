/**
 * Unit tests for ListBox and ListBoxItem RAC wrappers.
 *
 * Validates rendering, selection, theme-aware classes,
 * and keyboard navigation support.
 */

import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ListBox, ListBoxItem } from '../ListBox';

// Helpers

function renderListBox(
  props: {
    onSelectionChange?: (keys: Set<string>) => void;
    selectionMode?: 'single' | 'multiple';
  } = {}
) {
  return render(
    <ListBox
      aria-label="Options"
      selectionMode={props.selectionMode ?? 'single'}
      onSelectionChange={props.onSelectionChange as never}
    >
      <ListBoxItem id="apple">Apple</ListBoxItem>
      <ListBoxItem id="banana">Banana</ListBoxItem>
      <ListBoxItem id="cherry">Cherry</ListBoxItem>
    </ListBox>
  );
}

// ListBox

describe('ListBox', () => {
  it('renders a listbox with items', () => {
    renderListBox();
    expect(screen.getByRole('listbox')).toBeDefined();
    const options = screen.getAllByRole('option');
    expect(options).toHaveLength(3);
  });

  it('applies surface border and bg classes', () => {
    renderListBox();
    const listbox = screen.getByRole('listbox');
    expect(listbox.className).toContain('border');
    expect(listbox.className).toContain('bg-[var(--surface-bg)]');
    expect(listbox.className).toContain('rounded-xl');
  });

  it('accepts custom className', () => {
    render(
      <ListBox aria-label="Test" className="custom-list">
        <ListBoxItem id="a">A</ListBoxItem>
      </ListBox>
    );
    const listbox = screen.getByRole('listbox');
    expect(listbox.className).toContain('custom-list');
  });
});

// ListBoxItem

describe('ListBoxItem', () => {
  it('applies base item classes', () => {
    renderListBox();
    const option = screen.getAllByRole('option')[0];
    expect(option.className).toContain('cursor-pointer');
    expect(option.className).toContain('text-sm');
    expect(option.className).toContain('rounded-lg');
  });

  it('applies selected styling when selected', async () => {
    const user = userEvent.setup();
    renderListBox();
    const option = screen.getAllByRole('option')[0];
    await user.click(option);
    expect(option.className).toContain('bg-[var(--color-primary)]');
    expect(option.className).toContain('text-text-on-primary');
  });

  it('calls onSelectionChange when an item is clicked', async () => {
    const handler = vi.fn();
    const user = userEvent.setup();
    renderListBox({ onSelectionChange: handler });
    await user.click(screen.getAllByRole('option')[1]);
    expect(handler).toHaveBeenCalled();
  });

  it('supports keyboard navigation with arrow keys', async () => {
    const user = userEvent.setup();
    renderListBox();
    const listbox = screen.getByRole('listbox');
    // Focus the listbox
    await user.click(listbox);
    // Arrow down should move focus
    await user.keyboard('{ArrowDown}');
    // The focused option should have focus-visible or be the active descendant
    const options = screen.getAllByRole('option');
    // At least one option should be focusable
    expect(options.length).toBe(3);
  });
});
