/**
 * Spaces SDK, ui: buttons, toggles, toolbars and tooltips.
 * Every story takes its parts from the entry point, `@medialake/spaces-sdk/ui`.
 */
import { useState } from 'react';
import type { Meta, StoryObj } from '@storybook/react';
import { Button, ButtonGroup, ToggleButton, Toolbar, Tooltip } from '@medialake/spaces-sdk/ui';
import { MODES } from './modes';

const meta: Meta<typeof Button> = {
  title: 'Spaces SDK/UI/Buttons',
  component: Button,
  subcomponents: { ButtonGroup, ToggleButton, Toolbar, Tooltip } as never,
  tags: ['autodocs'],
  parameters: { layout: 'padded' },
};
export default meta;
type Story = StoryObj<typeof Button>;

function Demo() {
  const [pinned, setPinned] = useState(false);
  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-2">
        <Button>Default</Button>
        <Button variant="primary">Primary</Button>
        <Button variant="secondary">Secondary</Button>
        <Button variant="outline">Outline</Button>
        <Button variant="ghost">Ghost</Button>
        <Button variant="danger">Danger</Button>
        <Button isDisabled>Disabled</Button>
        <Button size="sm">Small</Button>
      </div>
      <ButtonGroup>
        <Button variant="outline">Day</Button>
        <Button variant="outline">Week</Button>
        <Button variant="outline">Month</Button>
      </ButtonGroup>
      <Toolbar aria-label="Formatting" className="flex items-center gap-2">
        <ToggleButton isSelected={pinned} onChange={setPinned} size="sm">
          {pinned ? 'Pinned' : 'Pin'}
        </ToggleButton>
        <Tooltip content="Opens the help page" placement="bottom">
          <Button size="sm" variant="ghost">
            Hover for help
          </Button>
        </Tooltip>
      </Toolbar>
    </div>
  );
}

export const Overview: Story = { render: () => <Demo /> };
export const DarkGlass: Story = { render: () => <Demo />, globals: MODES.DarkGlass };
export const DarkSolid: Story = { render: () => <Demo />, globals: MODES.DarkSolid };
export const LightGlass: Story = { render: () => <Demo />, globals: MODES.LightGlass };
export const LightSolid: Story = { render: () => <Demo />, globals: MODES.LightSolid };
