import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { TabStrip } from '../TabStrip';
import * as barrel from '../index';

const HERE = dirname(fileURLToPath(import.meta.url));

const tabs = [
  { id: 'a', title: 'Festival clips' },
  { id: 'b', title: 'Mayor interview' },
  { id: 'c', title: 'Drone shots' },
];

function setup(props: Partial<Parameters<typeof TabStrip>[0]> = {}) {
  const onSelect = vi.fn();
  const onClose = vi.fn();
  render(
    <TabStrip
      tabs={tabs}
      activeId="b"
      onSelect={onSelect}
      onClose={onClose}
      aria-label="Results"
      closeLabel={(t) => `Close ${t}`}
      overflowLabel={(n) => `${n} more tabs`}
      {...props}
    />
  );
  return { onSelect, onClose };
}

describe('TabStrip', () => {
  it('is a tablist with one selected tab, the only one in the tab order', () => {
    setup();
    expect(screen.getByRole('tablist', { name: 'Results' })).toBeInTheDocument();
    const all = screen.getAllByRole('tab');
    expect(all.map((t) => t.textContent)).toEqual([
      'Festival clips',
      'Mayor interview',
      'Drone shots',
    ]);
    expect(all.map((t) => t.getAttribute('aria-selected'))).toEqual(['false', 'true', 'false']);
    expect(all.map((t) => t.tabIndex)).toEqual([-1, 0, -1]);
  });

  it('with no active tab, the first is in the tab order', () => {
    setup({ activeId: null });
    expect(screen.getAllByRole('tab').map((t) => t.tabIndex)).toEqual([0, -1, -1]);
  });

  it('clicking a tab selects it', async () => {
    const { onSelect } = setup();
    await userEvent.click(screen.getByRole('tab', { name: 'Drone shots' }));
    expect(onSelect).toHaveBeenCalledWith('c');
  });

  it('the close button sits beside the tab, is named, and closes that tab', async () => {
    const { onClose, onSelect } = setup();
    const close = screen.getByRole('button', { name: 'Close Festival clips' });
    expect(screen.getByRole('tab', { name: 'Festival clips' })).not.toContainElement(close);
    await userEvent.click(close);
    expect(onClose).toHaveBeenCalledWith('a');
    expect(onSelect).not.toHaveBeenCalled();
  });

  it('arrow keys, Home and End move and select; Delete closes', async () => {
    const { onSelect, onClose } = setup();
    screen.getByRole('tab', { name: 'Mayor interview' }).focus();
    await userEvent.keyboard('{ArrowRight}');
    expect(onSelect).toHaveBeenLastCalledWith('c');
    expect(screen.getByRole('tab', { name: 'Drone shots' })).toHaveFocus();
    await userEvent.keyboard('{ArrowRight}');
    expect(onSelect).toHaveBeenLastCalledWith('a');
    await userEvent.keyboard('{ArrowLeft}');
    expect(onSelect).toHaveBeenLastCalledWith('c');
    await userEvent.keyboard('{Home}');
    expect(onSelect).toHaveBeenLastCalledWith('a');
    await userEvent.keyboard('{End}');
    expect(onSelect).toHaveBeenLastCalledWith('c');
    await userEvent.keyboard('{Delete}');
    expect(onClose).toHaveBeenLastCalledWith('c');
  });

  it('a fixed tab has no close button, is marked, and Delete on it closes nothing', async () => {
    const { onClose } = setup({
      tabs: [{ id: 'f', title: 'Activity', fixed: true }, ...tabs],
      activeId: 'f',
    });
    expect(screen.queryByRole('button', { name: 'Close Activity' })).toBeNull();
    expect(screen.getByRole('tab', { name: 'Activity' })).toHaveAttribute('data-fixed');
    expect(screen.getByRole('tab', { name: 'Drone shots' })).not.toHaveAttribute('data-fixed');
    screen.getByRole('tab', { name: 'Activity' }).focus();
    await userEvent.keyboard('{Delete}');
    expect(onClose).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: 'Close Drone shots' })).toBeInTheDocument();
  });

  it('without onClose there are no close buttons', () => {
    setup({ onClose: undefined });
    expect(screen.queryByRole('button', { name: /Close/ })).toBeNull();
  });

  it('shows no overflow button when nothing overflows', () => {
    setup();
    expect(screen.queryByRole('button', { name: /more tabs/ })).toBeNull();
  });

  it('lists overflow tabs in a menu and selects the one picked', async () => {
    const { onSelect } = setup({ overflow: [{ id: 'o1', title: 'Oldest search' }] });
    await userEvent.click(screen.getByRole('button', { name: '1 more tabs' }));
    await userEvent.click(await screen.findByRole('menuitem', { name: 'Oldest search' }));
    expect(onSelect).toHaveBeenCalledWith('o1');
  });

  it('links the selected tab to the panel id the caller renders', () => {
    setup({ idPrefix: 'results' });
    expect(screen.getByRole('tab', { name: 'Mayor interview' })).toHaveAttribute(
      'aria-controls',
      'results-panel'
    );
    expect(screen.getByRole('tab', { name: 'Festival clips' })).not.toHaveAttribute(
      'aria-controls'
    );
  });

  it('is exported from the primitives barrel', () => {
    expect(barrel.TabStrip).toBe(TabStrip);
  });

  it('has a story per theme mode (light and dark, glass and solid)', () => {
    const story = readFileSync(join(HERE, '../TabStrip.stories.tsx'), 'utf8');
    for (const name of ['DarkGlass', 'DarkSolid', 'LightGlass', 'LightSolid']) {
      expect(story).toContain(`export const TabStrip${name}`);
    }
  });

  it('uses semantic tokens only (no raw colours)', () => {
    const source = readFileSync(join(HERE, '../TabStrip.tsx'), 'utf8');
    expect(source).not.toMatch(/#[0-9a-fA-F]{3,6}\b|rgb\(|bg-(gray|slate|blue|white|black)-/);
  });
});
