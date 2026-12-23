/**
 * Spaces SDK, ui: tabs in their three looks.
 */
import type { Meta, StoryObj } from '@storybook/react';
import { Tab, TabList, TabPanel, Tabs } from '@medialake/spaces-sdk/ui';
import { MODES } from './modes';

const meta: Meta<typeof Tabs> = {
  title: 'Spaces SDK/UI/Tabs',
  component: Tabs,
  subcomponents: { TabList, Tab, TabPanel } as never,
  tags: ['autodocs'],
  parameters: { layout: 'padded' },
};
export default meta;
type Story = StoryObj<typeof Tabs>;

function Demo() {
  return (
    <div className="flex flex-col gap-6">
      {(['underline', 'folder', 'segmented'] as const).map((variant) => (
        <Tabs key={variant}>
          <TabList aria-label={`Sections, ${variant}`} variant={variant}>
            <Tab id="files">Files</Tab>
            <Tab id="people">People</Tab>
            <Tab id="activity">Activity</Tab>
          </TabList>
          <TabPanel id="files" className="pt-3 text-sm text-[var(--color-text-secondary)]">
            The files panel ({variant}).
          </TabPanel>
          <TabPanel id="people" className="pt-3 text-sm text-[var(--color-text-secondary)]">
            The people panel ({variant}).
          </TabPanel>
          <TabPanel id="activity" className="pt-3 text-sm text-[var(--color-text-secondary)]">
            The activity panel ({variant}).
          </TabPanel>
        </Tabs>
      ))}
    </div>
  );
}

export const Overview: Story = { render: () => <Demo /> };
export const DarkGlass: Story = { render: () => <Demo />, globals: MODES.DarkGlass };
export const DarkSolid: Story = { render: () => <Demo />, globals: MODES.DarkSolid };
export const LightGlass: Story = { render: () => <Demo />, globals: MODES.LightGlass };
export const LightSolid: Story = { render: () => <Demo />, globals: MODES.LightSolid };
