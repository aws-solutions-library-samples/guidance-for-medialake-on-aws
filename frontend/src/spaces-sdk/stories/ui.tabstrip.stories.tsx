/**
 * Spaces SDK, ui: the tab strip (closable tabs, the oldest in a "+N" menu), as Agents uses it.
 */
import { useState } from 'react';
import type { Meta, StoryObj } from '@storybook/react';
import { TabStrip } from '@medialake/spaces-sdk/ui';
import { MODES } from './modes';

const meta: Meta<typeof TabStrip> = {
  title: 'Spaces SDK/UI/Tab strip',
  component: TabStrip,
  tags: ['autodocs'],
  parameters: { layout: 'padded' },
};
export default meta;
type Story = StoryObj<typeof TabStrip>;

const START = [
  { id: 's1', title: 'harbour festival' },
  { id: 'a1', title: 'harbour-festival-1.mp4' },
  { id: 's2', title: 'mayor interview' },
];
const OVERFLOW = [
  { id: 'o1', title: 'topic 1' },
  { id: 'o2', title: 'topic 2' },
];

function Demo() {
  const [tabs, setTabs] = useState(START);
  const [active, setActive] = useState<string | null>('a1');
  return (
    <div className="w-[560px] rounded-lg border border-[var(--surface-border)]">
      <TabStrip
        tabs={tabs}
        overflow={OVERFLOW}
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
    </div>
  );
}

export const Overview: Story = { render: () => <Demo /> };
export const DarkGlass: Story = { render: () => <Demo />, globals: MODES.DarkGlass };
export const DarkSolid: Story = { render: () => <Demo />, globals: MODES.DarkSolid };
export const LightGlass: Story = { render: () => <Demo />, globals: MODES.LightGlass };
export const LightSolid: Story = { render: () => <Demo />, globals: MODES.LightSolid };
