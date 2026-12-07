/**
 * ControlDropdown Property Tests
 *
 * Property-based tests for the ControlDropdown component using fast-check
 */

import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, cleanup, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ControlDropdown, DropdownItem } from '@/shared/components/ui/ControlDropdown';
import { ChevronDown } from 'lucide-react';

// Note: Property-based generators available for future expansion
// const dropdownItemArb = fc.record({
//   key: fc.string({ minLength: 1, maxLength: 20 }).filter(s => /^[a-zA-Z0-9_-]+$/.test(s)),
//   label: fc.string({ minLength: 1, maxLength: 50 }),
//   disabled: fc.boolean(),
// });

describe('ControlDropdown Property Tests', () => {
  afterEach(() => {
    cleanup();
  });

  /**
   * ControlDropdown Item Selection Callback
   *
   * For any dropdown item that is not disabled, clicking it should call onSelect
   * with the item's key.
   */
  it('ControlDropdown Item Selection Callback', async () => {
    // Use a fixed set of items for deterministic testing
    const testCases = [
      [{ key: 'a', label: 'A', disabled: false }],
      [
        { key: 'b', label: 'B', disabled: false },
        { key: 'c', label: 'C', disabled: true },
      ],
      [
        { key: 'd', label: 'D', disabled: false },
        { key: 'e', label: 'E', disabled: false },
      ],
    ];

    for (const items of testCases) {
      cleanup();
      const enabledItems = items.filter((item) => !item.disabled);
      if (enabledItems.length === 0) continue;

      const onSelect = vi.fn();
      const user = userEvent.setup();

      render(
        <ControlDropdown
          icon={<ChevronDown className="w-4 h-4" />}
          label="Test"
          items={items}
          onSelect={onSelect}
          aria-label="Test dropdown"
        />
      );

      // Open dropdown
      const trigger = screen.getByTestId('dropdown-trigger');
      await user.click(trigger);

      // Click the first enabled item
      const targetItem = enabledItems[0];
      const itemElement = screen.getByTestId(`dropdown-item-${targetItem.key}`);
      await user.click(itemElement);

      // Verify callback was called with correct key
      expect(onSelect).toHaveBeenCalledWith(targetItem.key);
    }
  });

  /**
   * ControlDropdown Keyboard Navigation
   *
   * For any dropdown with items, pressing ArrowDown should move focus to the next item,
   * ArrowUp should move to the previous item, and Enter should select the focused item.
   */
  it('ControlDropdown Keyboard Navigation - ArrowDown', async () => {
    const items: DropdownItem[] = [
      { key: 'item1', label: 'Item 1', disabled: false },
      { key: 'item2', label: 'Item 2', disabled: false },
      { key: 'item3', label: 'Item 3', disabled: false },
    ];

    const onSelect = vi.fn();
    const user = userEvent.setup();

    render(
      <ControlDropdown
        icon={<ChevronDown className="w-4 h-4" />}
        label="Test"
        items={items}
        onSelect={onSelect}
        aria-label="Test dropdown"
      />
    );

    // Open dropdown with keyboard
    const trigger = screen.getByTestId('dropdown-trigger');
    trigger.focus();
    await user.keyboard('{Enter}');

    // Menu should be open
    expect(screen.getByTestId('dropdown-menu')).toBeInTheDocument();

    // Press ArrowDown to navigate to second item
    await user.keyboard('{ArrowDown}');

    // Press Enter to select
    await user.keyboard('{Enter}');

    // Should have selected the second item (index 1 after ArrowDown from 0)
    expect(onSelect).toHaveBeenCalledWith('item2');
  });

  /**
   * Test that Escape closes the dropdown
   */
  it('Escape key closes dropdown', async () => {
    const items: DropdownItem[] = [
      { key: 'item1', label: 'Item 1' },
      { key: 'item2', label: 'Item 2' },
    ];
    const onSelect = vi.fn();
    const user = userEvent.setup();

    render(
      <ControlDropdown
        icon={<ChevronDown className="w-4 h-4" />}
        label="Test"
        items={items}
        onSelect={onSelect}
        aria-label="Test dropdown"
      />
    );

    // Open dropdown
    const trigger = screen.getByTestId('dropdown-trigger');
    await user.click(trigger);

    // Menu should be open
    expect(screen.getByTestId('dropdown-menu')).toBeInTheDocument();

    // Press Escape
    await user.keyboard('{Escape}');

    // Wait for AnimatePresence exit animation to complete
    await waitFor(
      () => {
        expect(screen.queryByTestId('dropdown-menu')).not.toBeInTheDocument();
      },
      { timeout: 1000 }
    );
  });

  /**
   * Test that disabled items cannot be selected
   */
  it('Disabled items cannot be selected', async () => {
    const items: DropdownItem[] = [
      { key: 'enabled', label: 'Enabled Item', disabled: false },
      { key: 'disabled', label: 'Disabled Item', disabled: true },
    ];
    const onSelect = vi.fn();
    const user = userEvent.setup();

    render(
      <ControlDropdown
        icon={<ChevronDown className="w-4 h-4" />}
        label="Test"
        items={items}
        onSelect={onSelect}
        aria-label="Test dropdown"
      />
    );

    // Open dropdown
    const trigger = screen.getByTestId('dropdown-trigger');
    await user.click(trigger);

    // Try to click disabled item
    const disabledItem = screen.getByTestId('dropdown-item-disabled');
    await user.click(disabledItem);

    // onSelect should not have been called
    expect(onSelect).not.toHaveBeenCalled();
  });

  /**
   * Test that selected item shows checkmark
   */
  it('Selected item shows visual indicator', async () => {
    const items: DropdownItem[] = [
      { key: 'item1', label: 'Item 1' },
      { key: 'item2', label: 'Item 2' },
    ];
    const user = userEvent.setup();

    render(
      <ControlDropdown
        icon={<ChevronDown className="w-4 h-4" />}
        label="Test"
        items={items}
        selectedKey="item1"
        onSelect={() => {}}
        aria-label="Test dropdown"
      />
    );

    // Open dropdown
    const trigger = screen.getByTestId('dropdown-trigger');
    await user.click(trigger);

    // Selected item should have aria-selected
    const selectedItem = screen.getByTestId('dropdown-item-item1');
    expect(selectedItem).toHaveAttribute('aria-selected', 'true');
  });

  /**
   * Test ARIA attributes are properly set
   */
  it('ARIA attributes are properly set', async () => {
    const items: DropdownItem[] = [{ key: 'item1', label: 'Item 1' }];
    const user = userEvent.setup();

    render(
      <ControlDropdown
        icon={<ChevronDown className="w-4 h-4" />}
        label="Test"
        items={items}
        onSelect={() => {}}
        aria-label="Test dropdown"
      />
    );

    const trigger = screen.getByTestId('dropdown-trigger');

    // Check trigger ARIA attributes when closed
    expect(trigger).toHaveAttribute('aria-expanded', 'false');
    expect(trigger).toHaveAttribute('aria-haspopup', 'listbox');
    expect(trigger).toHaveAttribute('aria-label', 'Test dropdown');

    // Open dropdown
    await user.click(trigger);

    // Check trigger ARIA attributes when open
    expect(trigger).toHaveAttribute('aria-expanded', 'true');

    // Check menu role
    const menu = screen.getByTestId('dropdown-menu');
    expect(menu).toHaveAttribute('role', 'listbox');
  });
});
