/**
 * TabStrip — closable tabs with an overflow menu, as the Agents results area uses them.
 *
 * Four fixed stories, one per mode: light and dark, glass (full effects) and solid (reduced
 * effects), set through the preview's own toolbar globals.
 */
import { useState } from 'react';
import type { Meta, StoryObj } from '@storybook/react';
import { FileVideo, Search } from 'lucide-react';
import { TabStrip, type TabStripItem } from './TabStrip';

const meta: Meta = {
  title: 'UI/Primitives/TabStrip',
  parameters: { layout: 'padded' },
};
export default meta;
type Story = StoryObj;

const MODES = {
  DarkGlass: { mode: 'dark', reduceEffects: 'off' },
  DarkSolid: { mode: 'dark', reduceEffects: 'on' },
  LightGlass: { mode: 'light', reduceEffects: 'off' },
  LightSolid: { mode: 'light', reduceEffects: 'on' },
} as const;

const searchIcon = <Search className="h-3.5 w-3.5" />;
const assetIcon = <FileVideo className="h-3.5 w-3.5" />;

const START: TabStripItem[] = [
  { id: 's1', title: 'harbour festival', icon: searchIcon },
  { id: 'a1', title: 'harbour-festival-1.mp4', icon: assetIcon },
  { id: 's2', title: 'mayor interview', icon: searchIcon },
  {
    id: 's3',
    title: 'a very long search that has to be cut off at the edge of its tab',
    icon: searchIcon,
  },
];

function Demo() {
  const [tabs, setTabs] = useState(START);
  const [active, setActive] = useState<string | null>('a1');
  const overflow: TabStripItem[] = [
    { id: 'o1', title: 'topic 1', icon: searchIcon },
    { id: 'o2', title: 'topic 2', icon: searchIcon },
  ];
  return (
    <div className="w-[640px] rounded-lg border border-[var(--surface-border)] surface-backdrop">
      <TabStrip
        tabs={tabs}
        overflow={overflow}
        activeId={active}
        onSelect={setActive}
        onClose={(id) => {
          setTabs((all) => all.filter((t) => t.id !== id));
          if (active === id) setActive(null);
        }}
        aria-label="Results"
        closeLabel={(title) => `Close ${title}`}
        overflowLabel={(n) => `${n} more tabs`}
      />
      <div className="p-3 text-sm text-[var(--color-text-secondary)]">
        Active: {active ?? 'none'}
      </div>
    </div>
  );
}

export const TabStripDarkGlass: Story = { render: () => <Demo />, globals: MODES.DarkGlass };
export const TabStripDarkSolid: Story = { render: () => <Demo />, globals: MODES.DarkSolid };
export const TabStripLightGlass: Story = { render: () => <Demo />, globals: MODES.LightGlass };
export const TabStripLightSolid: Story = { render: () => <Demo />, globals: MODES.LightSolid };
