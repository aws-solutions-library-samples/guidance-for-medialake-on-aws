/**
 * Spaces SDK, shell: the top-bar centre slot.
 *
 * In the application the shell owns the bar and its outlet; the story builds a small bar so
 * the slot has somewhere to show.
 */
import type { Meta, StoryObj } from '@storybook/react';
import { TopBarSlot } from '@medialake/spaces-sdk/shell';
import { Button } from '@medialake/spaces-sdk/ui';
import { TopBarSlotOutlet, TopBarSlotProvider } from '@/shared/components/ui/primitives';
import { MODES } from './modes';

const meta: Meta<typeof TopBarSlot> = {
  title: 'Spaces SDK/Shell/Top bar slot',
  component: TopBarSlot,
  tags: ['autodocs'],
  parameters: { layout: 'padded' },
};
export default meta;
type Story = StoryObj<typeof TopBarSlot>;

function Demo() {
  return (
    <TopBarSlotProvider>
      <div className="flex h-12 items-center gap-3 rounded-lg border border-[var(--surface-border)] px-3 surface-backdrop">
        <span className="text-sm font-semibold text-[var(--color-text)]">Product</span>
        <TopBarSlotOutlet aria-label="Space controls" />
      </div>
      <TopBarSlot>
        <Button size="sm" variant="ghost">
          Filter
        </Button>
        <Button size="sm">New</Button>
      </TopBarSlot>
    </TopBarSlotProvider>
  );
}

export const Overview: Story = { render: () => <Demo /> };
export const DarkGlass: Story = { render: () => <Demo />, globals: MODES.DarkGlass };
export const DarkSolid: Story = { render: () => <Demo />, globals: MODES.DarkSolid };
export const LightGlass: Story = { render: () => <Demo />, globals: MODES.LightGlass };
export const LightSolid: Story = { render: () => <Demo />, globals: MODES.LightSolid };
