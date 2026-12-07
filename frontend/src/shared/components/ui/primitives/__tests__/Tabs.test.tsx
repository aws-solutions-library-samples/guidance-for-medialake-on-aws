/**
 * Unit tests for Tabs, TabList, Tab, and TabPanel RAC wrappers.
 *
 * Validates rendering, selection, active tab styling, and keyboard navigation.
 */

import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Tabs, TabList, Tab, TabPanel } from '../Tabs';

function renderTabs(defaultSelectedKey?: string) {
  return render(
    <Tabs defaultSelectedKey={defaultSelectedKey ?? 'tab1'}>
      <TabList>
        <Tab id="tab1">First</Tab>
        <Tab id="tab2">Second</Tab>
        <Tab id="tab3">Third</Tab>
      </TabList>
      <TabPanel id="tab1">Content One</TabPanel>
      <TabPanel id="tab2">Content Two</TabPanel>
      <TabPanel id="tab3">Content Three</TabPanel>
    </Tabs>
  );
}

describe('Tabs', () => {
  it('renders all tabs and the selected panel', () => {
    renderTabs();
    expect(screen.getByRole('tab', { name: 'First' })).toBeDefined();
    expect(screen.getByRole('tab', { name: 'Second' })).toBeDefined();
    expect(screen.getByRole('tab', { name: 'Third' })).toBeDefined();
    expect(screen.getByRole('tabpanel')).toBeDefined();
    expect(screen.getByText('Content One')).toBeDefined();
  });

  it('shows correct panel for the selected tab', async () => {
    const user = userEvent.setup();
    renderTabs();

    // Initially tab1 is selected
    expect(screen.getByText('Content One')).toBeDefined();

    // Click second tab
    await user.click(screen.getByRole('tab', { name: 'Second' }));
    expect(screen.getByText('Content Two')).toBeDefined();
  });

  it('applies active tab styling on the selected tab', () => {
    renderTabs();
    const firstTab = screen.getByRole('tab', { name: 'First' });
    const secondTab = screen.getByRole('tab', { name: 'Second' });

    // First tab is selected — should have primary color classes
    expect(firstTab.className).toContain('text-[var(--color-primary)]');
    expect(firstTab.className).toContain('border-[var(--color-primary)]');

    // Second tab is not selected — should have secondary text color
    expect(secondTab.className).toContain('text-[var(--color-text-secondary)]');
    expect(secondTab.className).not.toContain('text-[var(--color-primary)]');
  });

  it('navigates between tabs with arrow keys', async () => {
    const user = userEvent.setup();
    renderTabs();

    // Focus the first tab
    await user.click(screen.getByRole('tab', { name: 'First' }));

    // Press ArrowRight to move to second tab
    await user.keyboard('{ArrowRight}');
    expect(screen.getByRole('tab', { name: 'Second' })).toHaveFocus();

    // Press ArrowRight again to move to third tab
    await user.keyboard('{ArrowRight}');
    expect(screen.getByRole('tab', { name: 'Third' })).toHaveFocus();

    // Press ArrowLeft to go back to second tab
    await user.keyboard('{ArrowLeft}');
    expect(screen.getByRole('tab', { name: 'Second' })).toHaveFocus();
  });

  it('applies tablist border-bottom styling', () => {
    renderTabs();
    const tablist = screen.getByRole('tablist');
    expect(tablist.className).toContain('border-b');
    expect(tablist.className).toContain('border-[var(--surface-border)]');
  });

  it('applies flex layout on tablist', () => {
    renderTabs();
    const tablist = screen.getByRole('tablist');
    expect(tablist.className).toContain('flex');
    expect(tablist.className).toContain('items-center');
  });

  it('renders with a different default selected key', () => {
    renderTabs('tab2');
    const secondTab = screen.getByRole('tab', { name: 'Second' });
    expect(secondTab.className).toContain('text-[var(--color-primary)]');
    expect(screen.getByText('Content Two')).toBeDefined();
  });

  it('applies outline-none on tab panel', () => {
    renderTabs();
    const panel = screen.getByRole('tabpanel');
    expect(panel.className).toContain('outline-none');
  });
});
