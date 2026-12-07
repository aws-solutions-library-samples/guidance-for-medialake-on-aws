/**
 * Both panel rails render tab bars of identical height, and the tabs fill the
 * rail's full width.
 *
 * Two reports, and the fix for the second undid part of the fix for the first,
 * so both are pinned here:
 *
 * 1. The right rail drops its segment-metadata tab for assets without segments,
 *    and the remaining tabs visibly grew — each tab was uncapped `flex-1`, so
 *    the ICON appeared to change size with the tab COUNT. The tabs are uncapped
 *    again (they must fill the rail), so the invariant is now enforced by a
 *    pinned icon size instead of a width cap: only the hit area varies.
 * 2. The right rail's tab bar was TALLER than the left's, because labels like
 *    "Asset Metadata" wrapped to two lines and the height was only a `min-h`.
 *    Height is now fixed and labels are single-line, so the two panel bodies
 *    start at the same y.
 *
 * jsdom resolves no layout, so height is asserted through the inline style
 * (which jsdom does reflect) and the rest through the class contract.
 */

import { describe, expect, it } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';
import { Brain, Cpu, FileText, MessageSquare } from 'lucide-react';
import { PanelTabBar } from '../PanelTabBar';
import type { PanelTabDescriptor } from '../types';

/** The right rail, at its widest: four tabs with long, wrap-prone labels. */
const FOUR: PanelTabDescriptor[] = [
  { id: 'details', label: 'Asset Metadata', icon: FileText, render: () => null },
  { id: 'ai', label: 'Entities', icon: Brain, render: () => null },
  { id: 'segments', label: 'Segment Metadata', icon: MessageSquare, render: () => null },
  { id: 'technical', label: 'Comments & Reviews', icon: Cpu, render: () => null },
];

// The same rail with segment metadata unavailable — the case that regressed.
const THREE = FOUR.filter((tab) => tab.id !== 'segments');

const renderBar = (tabs: PanelTabDescriptor[]) =>
  render(
    <PanelTabBar
      tabs={tabs}
      activeTab={tabs[0]!.id}
      onTabChange={() => {}}
      ariaLabel="Asset panels"
      idPrefix="probe"
    />
  );

const tabs = () => screen.getAllByRole('tab');
const tabClasses = () => tabs().map((t) => t.className.replace(/\s+/g, ' '));
const barHeight = () => (screen.getByRole('tablist') as HTMLElement).style.height;
const labelOf = (tab: HTMLElement) => tab.querySelector<HTMLElement>('[data-panel-tab-label]');
const iconBoxOf = (tab: HTMLElement) => tab.querySelector<HTMLElement>('[data-panel-tab-icon]');
const indicatorOf = (tab: HTMLElement) => tab.querySelector('[data-panel-tab-indicator]');
const iconSizes = () =>
  Array.from(document.querySelectorAll('svg')).map((svg) => svg.getAttribute('width'));

describe('PanelTabBar geometry', () => {
  it('gives both rails the same fixed tab-bar height, whatever the tab count', () => {
    renderBar(FOUR);
    const four = barHeight();
    cleanup();
    renderBar(THREE);
    const three = barHeight();

    expect(four).toBe(three);
    // Fixed, not a floor: a wrapping label must not be able to push it taller.
    // 56px is AssetDetailHeader's h-14 — the rails align with the bar above the
    // media on both edges. Change both together or the alignment silently breaks.
    expect(four).toBe('56px');
  });

  it('lets the tabs fill the rail instead of huddling in the middle', () => {
    renderBar(THREE);
    const tablist = screen.getByRole('tablist');

    expect(tablist.className).not.toContain('justify-center');
    for (const cls of tabClasses()) {
      expect(cls).toContain('flex-1');
      // A width cap would leave dead margins at the ends of the rail.
      expect(cls).not.toMatch(/max-w-\[\d+px\]/);
    }
  });

  it('renders every icon at the same pinned size, on either rail', () => {
    renderBar(FOUR);
    const four = iconSizes();
    cleanup();
    renderBar(THREE);
    const three = iconSizes();

    expect(new Set(four)).toEqual(new Set(['16']));
    expect(new Set(three)).toEqual(new Set(['16']));
  });

  it('sizes every tab box identically regardless of the count', () => {
    renderBar(FOUR);
    const four = tabClasses();
    cleanup();
    renderBar(THREE);
    const three = tabClasses();

    // Nothing about a tab's box depends on the count — only the resolved flex
    // width does, which is the point. Compared position-wise so the active tab's
    // colour classes (index 0) are matched against the other rail's active tab.
    expect(four[0]).toBe(three[0]);
    expect(four[1]).toBe(three[1]);
    // Every inactive tab is byte-identical: no per-index sizing.
    expect(new Set(four.slice(1)).size).toBe(1);
    expect(new Set(three.slice(1)).size).toBe(1);
  });

  it('reserves the same label block on every tab, wrapped or not', () => {
    // "Comments & Reviews" wraps; "Entities" does not. Both must reserve the same
    // height or their icons sit on different baselines.
    renderBar(FOUR);
    const heights = tabs().map((t) => labelOf(t)!.style.height);

    expect(new Set(heights).size).toBe(1);
    expect(heights[0]).toBe('25px');
  });

  it('allows two lines so a long label wraps instead of being cut', () => {
    renderBar(FOUR);
    for (const tab of tabs()) {
      const label = labelOf(tab)!;
      expect(label.className).toContain('line-clamp-2');
      // `truncate` would force one line and clip mid-word.
      expect(label.className).not.toContain('truncate');
    }
  });

  it('marks the active tab with a glowing icon, not a filled background', () => {
    renderBar(FOUR);
    const [active, inactive] = tabs();

    // The primary nav rail's treatment: a primary-coloured, glowing icon — not a
    // solid block of primary behind the whole tab.
    expect(active!.className).toContain('text-primary');
    expect(active!.className).not.toContain('bg-primary');
    expect(active!.className).not.toContain('text-text-secondary');
    expect(iconBoxOf(active!)!.style.filter).toContain('drop-shadow');

    // Inactive stays muted, and only lights up on hover.
    expect(inactive!.className).toContain('text-text-secondary');
    expect(iconBoxOf(inactive!)!.style.filter).toBe('');
  });

  it('backs the colour cue with a shape cue on the active tab', () => {
    renderBar(FOUR);
    const [active, inactive] = tabs();

    // WCAG 1.4.1: selection must not rest on hue alone.
    expect(indicatorOf(active!)).not.toBeNull();
    expect(indicatorOf(inactive!)).toBeNull();
  });

  it('exposes the untruncated name to pointer users via title', () => {
    renderBar(FOUR);
    expect(screen.getByRole('tab', { name: 'Asset Metadata' })).toHaveAttribute(
      'title',
      'Asset Metadata'
    );
  });

  it('prefers the long ariaLabel over the short visible label for title', () => {
    // How the right rail is wired: a short label that fits the rail, with the
    // full name kept as the accessible name.
    renderBar([
      {
        id: 'md',
        label: 'Metadata',
        ariaLabel: 'Asset Metadata',
        icon: FileText,
        render: () => null,
      },
    ]);
    const tab = screen.getByRole('tab', { name: 'Asset Metadata' });

    expect(tab).toHaveAttribute('title', 'Asset Metadata');
    expect(labelOf(tab)!.textContent).toBe('Metadata');
  });
});
