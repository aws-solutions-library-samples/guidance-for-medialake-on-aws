/**
 * PanelTabBar — Component Tests
 *
 * Verifies tab rendering, selection, click + keyboard navigation, roving
 * tabindex, and ARIA wiring (tablist / tab / aria-selected / aria-controls).
 */

import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { FileText, Brain, MessageSquare, Cpu } from 'lucide-react';

import { PanelTabBar } from '../PanelTabBar';
import { getPanelTabId, getPanelTabPanelId } from '../tabIds';
import type { PanelTabDescriptor } from '../types';

const TABS: PanelTabDescriptor[] = [
  { id: 'details', label: 'Details', icon: FileText, render: () => <div>details</div> },
  { id: 'ai', label: 'AI Analysis', icon: Brain, render: () => <div>ai</div> },
  {
    id: 'transcript',
    label: 'Transcript',
    icon: MessageSquare,
    render: () => <div>transcript</div>,
  },
  { id: 'technical', label: 'Technical', icon: Cpu, render: () => <div>technical</div> },
];

function setup(activeTab = 'details') {
  const onTabChange = vi.fn();
  render(
    <PanelTabBar
      tabs={TABS}
      activeTab={activeTab}
      onTabChange={onTabChange}
      ariaLabel="Asset panels"
      idPrefix="right-panel"
    />
  );
  return { onTabChange };
}

afterEach(() => {
  cleanup();
});

describe('PanelTabBar', () => {
  it('renders a tablist with all four tabs', () => {
    setup();

    expect(screen.getByRole('tablist', { name: 'Asset panels' })).toBeInTheDocument();
    expect(screen.getAllByRole('tab')).toHaveLength(4);
    expect(screen.getByRole('tab', { name: 'Details' })).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: 'AI Analysis' })).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: 'Transcript' })).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: 'Technical' })).toBeInTheDocument();
  });

  it('marks the active tab with aria-selected', () => {
    setup('ai');

    expect(screen.getByRole('tab', { name: 'AI Analysis' })).toHaveAttribute(
      'aria-selected',
      'true'
    );
    expect(screen.getByRole('tab', { name: 'Details' })).toHaveAttribute('aria-selected', 'false');
  });

  it('applies roving tabindex (active=0, others=-1)', () => {
    setup('transcript');

    expect(screen.getByRole('tab', { name: 'Transcript' })).toHaveAttribute('tabindex', '0');
    expect(screen.getByRole('tab', { name: 'Details' })).toHaveAttribute('tabindex', '-1');
  });

  it('calls onTabChange when a tab is clicked', async () => {
    const user = userEvent.setup();
    const { onTabChange } = setup('details');

    await user.click(screen.getByRole('tab', { name: 'Technical' }));
    expect(onTabChange).toHaveBeenCalledWith('technical');
  });

  it('navigates with ArrowRight (and wraps at the end)', async () => {
    const user = userEvent.setup();
    const { onTabChange } = setup('technical');

    screen.getByRole('tab', { name: 'Technical' }).focus();
    await user.keyboard('{ArrowRight}');
    // technical is last → wraps to first (details)
    expect(onTabChange).toHaveBeenCalledWith('details');
  });

  it('navigates with ArrowLeft (and wraps at the start)', async () => {
    const user = userEvent.setup();
    const { onTabChange } = setup('details');

    screen.getByRole('tab', { name: 'Details' }).focus();
    await user.keyboard('{ArrowLeft}');
    // details is first → wraps to last (technical)
    expect(onTabChange).toHaveBeenCalledWith('technical');
  });

  it('supports Home and End keys', async () => {
    const user = userEvent.setup();
    const { onTabChange } = setup('ai');

    screen.getByRole('tab', { name: 'AI Analysis' }).focus();
    await user.keyboard('{End}');
    expect(onTabChange).toHaveBeenCalledWith('technical');

    await user.keyboard('{Home}');
    expect(onTabChange).toHaveBeenCalledWith('details');
  });

  it('wires each tab aria-controls to its tabpanel id', () => {
    setup();

    const detailsTab = screen.getByRole('tab', { name: 'Details' });
    expect(detailsTab).toHaveAttribute('id', getPanelTabId('right-panel', 'details'));
    expect(detailsTab).toHaveAttribute(
      'aria-controls',
      getPanelTabPanelId('right-panel', 'details')
    );
  });
});
