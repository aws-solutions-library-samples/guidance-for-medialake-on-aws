/**
 * TabbedSidePanel — Component Tests
 *
 * Verifies that the tabbed panel composes the SidePanel shell correctly:
 * renders the tab bar + active content when open, switches content on tab
 * change, hides the body when collapsed, keeps the resize handle, and wires
 * the tabpanel ARIA attributes.
 */

import React from 'react';
import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { FileText, Brain, MessageSquare, Cpu } from 'lucide-react';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

vi.mock('@/hooks/useResizable', () => ({
  useResizable: ({ initialWidth }: { initialWidth: number }) => ({
    width: initialWidth,
    isResizing: false,
    resizeHandleProps: { onMouseDown: vi.fn() },
  }),
}));

vi.mock('framer-motion', () => {
  const passthrough =
    (Tag: 'div' | 'aside') =>
    ({ children, ...props }: Record<string, unknown> & { children?: React.ReactNode }) => {
      // eslint-disable-next-line @typescript-eslint/no-unused-vars
      const { initial, animate, exit, variants, transition, layout, ...rest } = props;
      return React.createElement(Tag, rest, children);
    };
  return {
    AnimatePresence: ({ children }: { children: React.ReactNode }) => <>{children}</>,
    motion: { div: passthrough('div'), aside: passthrough('aside') },
  };
});

import { TabbedSidePanel } from '../TabbedSidePanel';
import type { PanelTabDescriptor } from '../types';

const TABS: PanelTabDescriptor[] = [
  { id: 'details', label: 'Details', icon: FileText, render: () => <div>details content</div> },
  { id: 'ai', label: 'AI Analysis', icon: Brain, render: () => <div>ai content</div> },
  {
    id: 'transcript',
    label: 'Transcript',
    icon: MessageSquare,
    render: () => <div>transcript content</div>,
  },
  { id: 'technical', label: 'Technical', icon: Cpu, render: () => <div>technical content</div> },
];

interface Overrides {
  isOpen?: boolean;
  activeTab?: string;
  fillWidth?: boolean;
}

function setup(overrides: Overrides = {}) {
  const onTabChange = vi.fn();
  const onToggle = vi.fn();
  const utils = render(
    <TabbedSidePanel
      tabs={TABS}
      activeTab={overrides.activeTab ?? 'details'}
      onTabChange={onTabChange}
      tablistLabel="Asset panels"
      isOpen={overrides.isOpen ?? true}
      onToggle={onToggle}
      width={320}
      fillWidth={overrides.fillWidth}
      resizable={!overrides.fillWidth}
      ariaLabel="Asset metadata panel"
      idPrefix="right-panel"
    />
  );
  return { onTabChange, onToggle, ...utils };
}

afterEach(() => {
  cleanup();
});

describe('TabbedSidePanel', () => {
  it('renders the tab bar and the active tab content when open', () => {
    setup({ activeTab: 'details' });

    expect(screen.getByRole('tablist', { name: 'Asset panels' })).toBeInTheDocument();
    expect(screen.getByText('details content')).toBeInTheDocument();
    // Non-active content is not mounted
    expect(screen.queryByText('ai content')).not.toBeInTheDocument();
  });

  it('renders the content for the active tab', () => {
    setup({ activeTab: 'technical' });

    expect(screen.getByText('technical content')).toBeInTheDocument();
    expect(screen.queryByText('details content')).not.toBeInTheDocument();
  });

  it('switches content when the activeTab prop changes', () => {
    const { rerender } = setup({ activeTab: 'details' });
    expect(screen.getByText('details content')).toBeInTheDocument();

    rerender(
      <TabbedSidePanel
        tabs={TABS}
        activeTab="ai"
        onTabChange={vi.fn()}
        tablistLabel="Asset panels"
        isOpen
        onToggle={vi.fn()}
        width={320}
        idPrefix="right-panel"
      />
    );

    expect(screen.getByText('ai content')).toBeInTheDocument();
    expect(screen.queryByText('details content')).not.toBeInTheDocument();
  });

  it('calls onTabChange when a tab is clicked', async () => {
    const user = userEvent.setup();
    const { onTabChange } = setup({ activeTab: 'details' });

    await user.click(screen.getByRole('tab', { name: 'Transcript' }));
    expect(onTabChange).toHaveBeenCalledWith('transcript');
  });

  it('renders an unlabeled full-height rail that expands the panel', async () => {
    const user = userEvent.setup();
    const { onToggle } = setup({ isOpen: false });

    expect(screen.queryByRole('tablist')).not.toBeInTheDocument();
    expect(screen.queryByText('details content')).not.toBeInTheDocument();
    expect(screen.queryByText('Metadata')).not.toBeInTheDocument();

    const rail = screen.getByRole('complementary', { name: 'Asset metadata panel' });
    expect(rail).toHaveStyle({ width: '32px', height: '100%' });
    expect(rail.parentElement).toHaveClass('h-full');

    await user.click(rail);
    expect(onToggle).toHaveBeenCalledOnce();
  });

  it('keeps the resize handle available when open', () => {
    setup();

    // SidePanel renders resize separators when resizable + open
    expect(screen.getAllByRole('separator').length).toBeGreaterThan(0);
  });

  it('fills a stacked tablet row without exposing resize handles', () => {
    setup({ fillWidth: true });

    const panel = screen.getByRole('complementary', { name: 'Asset metadata panel' });
    expect(panel).toHaveStyle({ width: '100%' });
    expect(screen.queryByRole('separator')).toBeNull();
  });

  it('wires the tabpanel ARIA attributes to the active tab', () => {
    setup({ activeTab: 'ai' });

    const tabpanel = screen.getByRole('tabpanel');
    expect(tabpanel).toHaveAttribute('id', 'right-panel-tabpanel-ai');
    expect(tabpanel).toHaveAttribute('aria-labelledby', 'right-panel-tab-ai');
  });

  it('falls back to the first tab when activeTab is unknown', () => {
    setup({ activeTab: 'does-not-exist' });

    expect(screen.getByText('details content')).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: 'Details' })).toHaveAttribute('aria-selected', 'true');
  });
});
