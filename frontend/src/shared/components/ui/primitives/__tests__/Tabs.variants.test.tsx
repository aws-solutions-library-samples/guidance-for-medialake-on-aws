/**
 * Tabs variants (folder, segmented): still a WAI-ARIA tablist, with icons and
 * indicators, and keyboard navigation unchanged.
 */

import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Tabs, TabList, Tab, TabPanel, type TabsVariant } from '../Tabs';

function renderVariant(variant: TabsVariant) {
  return render(
    <Tabs defaultSelectedKey="params">
      <TabList aria-label="Node sections" variant={variant}>
        <Tab
          id="params"
          icon={<svg data-testid="icon-params" aria-hidden="true" />}
          indicator={<span>3 changed</span>}
          compactIndicator={<span data-testid="badge">3</span>}
        >
          Parameters
        </Tab>
        <Tab id="settings" icon={<svg aria-hidden="true" />}>
          Settings
        </Tab>
        <Tab id="docs">Docs</Tab>
      </TabList>
      <TabPanel id="params">P body</TabPanel>
      <TabPanel id="settings">S body</TabPanel>
      <TabPanel id="docs">D body</TabPanel>
    </Tabs>
  );
}

describe.each<TabsVariant>(['folder', 'segmented'])('Tabs variant %s', (variant) => {
  it('is a tablist of tabs, not a radio group', () => {
    renderVariant(variant);
    expect(screen.getByRole('tablist', { name: 'Node sections' })).toBeDefined();
    expect(screen.getAllByRole('tab')).toHaveLength(3);
    expect(screen.queryByRole('radio')).toBeNull();
  });

  it('keeps the indicator words in the tab name and hides the badge from it', () => {
    renderVariant(variant);
    const tab = screen.getByRole('tab', { name: /Parameters/ });
    expect(tab.textContent).toContain('3 changed');
    expect(screen.getByTestId('icon-params')).toBeDefined();
    const badgeSlot = screen.getByTestId('badge').closest('[data-slot="compact-indicator"]');
    expect(badgeSlot?.getAttribute('aria-hidden')).toBe('true');
  });

  it('moves selection with the arrow keys', async () => {
    const user = userEvent.setup();
    renderVariant(variant);
    await user.click(screen.getByRole('tab', { name: /Parameters/ }));
    await user.keyboard('{ArrowRight}');
    expect(screen.getByRole('tab', { name: 'Settings' }).getAttribute('aria-selected')).toBe(
      'true'
    );
    expect(screen.getByText('S body')).toBeDefined();
    await user.keyboard('{End}');
    expect(screen.getByRole('tab', { name: 'Docs' }).getAttribute('aria-selected')).toBe('true');
  });

  it('lays the tabs out full width and equal', () => {
    renderVariant(variant);
    const list = screen.getByRole('tablist');
    expect(list.className).toContain('grid');
    expect(list.className).toContain('auto-cols-fr');
    expect(list.className).toContain('@container');
  });
});

describe('Tabs folder variant', () => {
  it('marks the selected tab with a primary underline and weight 600', () => {
    renderVariant('folder');
    const selected = screen.getByRole('tab', { name: /Parameters/ });
    expect(selected.className).toContain('border-b-[var(--color-primary)]');
    expect(selected.className).toContain('font-semibold');
    const other = screen.getByRole('tab', { name: 'Settings' });
    expect(other.className).not.toContain('font-semibold');
  });
});

describe('Tabs underline variant (default)', () => {
  it('renders a plain tab unchanged when no decoration is passed', () => {
    render(
      <Tabs defaultSelectedKey="a">
        <TabList>
          <Tab id="a">A</Tab>
        </TabList>
        <TabPanel id="a">a</TabPanel>
      </Tabs>
    );
    const tab = screen.getByRole('tab', { name: 'A' });
    expect(tab.querySelector('[data-slot="indicator"]')).toBeNull();
    expect(tab.className).toContain('border-b-2');
  });
});
