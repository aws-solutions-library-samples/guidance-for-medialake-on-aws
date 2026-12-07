/**
 * Unit tests for Menu, MenuItem, and MenuSeparator RAC wrappers.
 *
 * Validates trigger rendering, menu opening on click, item display,
 * onAction callback, Escape to close, and separator rendering.
 */

import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Button } from '../Button';
import { Menu, MenuItem, MenuSeparator } from '../Menu';

// Helpers

function renderMenu(props: { onAction?: (key: React.Key) => void } = {}) {
  return render(
    <Menu
      menuChildren={
        <>
          <MenuItem id="edit">Edit</MenuItem>
          <MenuItem id="duplicate">Duplicate</MenuItem>
          <MenuSeparator />
          <MenuItem id="delete">Delete</MenuItem>
        </>
      }
      onAction={props.onAction}
    >
      <Button>Actions</Button>
    </Menu>
  );
}

// Menu

describe('Menu', () => {
  it('renders the trigger element', () => {
    renderMenu();
    expect(screen.getByRole('button', { name: 'Actions' })).toBeDefined();
  });

  it('opens menu on trigger click', async () => {
    const user = userEvent.setup();
    renderMenu();
    await user.click(screen.getByRole('button', { name: 'Actions' }));
    expect(screen.getByRole('menu')).toBeDefined();
  });

  it('shows all menu items when opened', async () => {
    const user = userEvent.setup();
    renderMenu();
    await user.click(screen.getByRole('button', { name: 'Actions' }));
    const items = screen.getAllByRole('menuitem');
    expect(items).toHaveLength(3);
    expect(items[0].textContent).toContain('Edit');
    expect(items[1].textContent).toContain('Duplicate');
    expect(items[2].textContent).toContain('Delete');
  });

  it('calls onAction when a menu item is clicked', async () => {
    const handler = vi.fn();
    const user = userEvent.setup();
    renderMenu({ onAction: handler });
    await user.click(screen.getByRole('button', { name: 'Actions' }));
    const items = screen.getAllByRole('menuitem');
    await user.click(items[0]);
    // RAC >= 1.12 passes the triggering event as a second onAction argument.
    expect(handler).toHaveBeenCalledTimes(1);
    expect(handler.mock.calls[0][0]).toBe('edit');
  });

  it('closes menu on Escape', async () => {
    const user = userEvent.setup();
    renderMenu();
    await user.click(screen.getByRole('button', { name: 'Actions' }));
    expect(screen.getByRole('menu')).toBeDefined();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('menu')).toBeNull();
  });

  it('calls root-level onAction with the compound Popover/Menu API', async () => {
    // Regression: the compound path only wired onAction from Menu.Menu,
    // silently dropping the documented root-level prop (broke the dashboard
    // switcher's "New dashboard…" item).
    const handler = vi.fn();
    const user = userEvent.setup();
    render(
      <Menu onAction={handler}>
        <Button>Actions</Button>
        <Menu.Popover>
          <Menu.Menu aria-label="Actions">
            <Menu.Item id="new">New</Menu.Item>
          </Menu.Menu>
        </Menu.Popover>
      </Menu>
    );
    await user.click(screen.getByRole('button', { name: 'Actions' }));
    await user.click(screen.getByRole('menuitem', { name: 'New' }));
    expect(handler).toHaveBeenCalledTimes(1);
    expect(handler.mock.calls[0][0]).toBe('new');
  });

  it('prefers Menu.Menu-level onAction over the root-level prop', async () => {
    const rootHandler = vi.fn();
    const innerHandler = vi.fn();
    const user = userEvent.setup();
    render(
      <Menu onAction={rootHandler}>
        <Button>Actions</Button>
        <Menu.Popover>
          <Menu.Menu aria-label="Actions" onAction={innerHandler}>
            <Menu.Item id="new">New</Menu.Item>
          </Menu.Menu>
        </Menu.Popover>
      </Menu>
    );
    await user.click(screen.getByRole('button', { name: 'Actions' }));
    await user.click(screen.getByRole('menuitem', { name: 'New' }));
    expect(innerHandler).toHaveBeenCalledTimes(1);
    expect(rootHandler).not.toHaveBeenCalled();
  });
});

// MenuItem

describe('MenuItem', () => {
  it('applies base item classes', async () => {
    const user = userEvent.setup();
    renderMenu();
    await user.click(screen.getByRole('button', { name: 'Actions' }));
    const item = screen.getAllByRole('menuitem')[0];
    expect(item.className).toContain('cursor-pointer');
    expect(item.className).toContain('text-sm');
    expect(item.className).toContain('rounded-lg');
  });
});

// MenuSeparator

describe('MenuSeparator', () => {
  it('renders a separator element inside the menu', async () => {
    const user = userEvent.setup();
    renderMenu();
    await user.click(screen.getByRole('button', { name: 'Actions' }));
    const separator = screen.getByRole('separator');
    expect(separator).toBeDefined();
    expect(separator.className).toContain('border-t');
  });
});
