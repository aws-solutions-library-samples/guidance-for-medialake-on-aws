/**
 * Spaces SDK, ui: surfaces, separators and status displays.
 */
import { useState } from 'react';
import type { Meta, StoryObj } from '@storybook/react';
import {
  Avatar,
  Badge,
  Chip,
  ProgressBar,
  Separator,
  Skeleton,
  Spinner,
  Surface,
} from '@medialake/spaces-sdk/ui';
import { MODES } from './modes';

const meta: Meta<typeof Surface> = {
  title: 'Spaces SDK/UI/Surfaces and status',
  component: Surface,
  subcomponents: { Separator, Badge, Chip, Avatar, Spinner, Skeleton, ProgressBar } as never,
  tags: ['autodocs'],
  parameters: { layout: 'padded' },
};
export default meta;
type Story = StoryObj<typeof Surface>;

function Demo() {
  const [tags, setTags] = useState(['hero', 'promo']);
  return (
    <Surface variant="card" className="flex w-96 flex-col gap-3 p-4">
      <div className="flex items-center gap-3">
        <Avatar initials="ML" size="md" />
        <div className="flex flex-col">
          <span className="text-sm font-medium text-[var(--color-text)]">Media Lake</span>
          <span className="text-xs text-[var(--color-text-secondary)]">Example card</span>
        </div>
        <Badge variant="success" className="ml-auto">
          Ready
        </Badge>
      </div>
      <Separator />
      <div className="flex flex-wrap gap-2">
        {tags.map((tag) => (
          <Chip
            key={tag}
            size="sm"
            onClose={() => setTags(tags.filter((t) => t !== tag))}
            closeLabel={`Remove ${tag}`}
          >
            {tag}
          </Chip>
        ))}
      </div>
      <ProgressBar label="Upload" value={60} />
      <div className="flex items-center gap-3">
        <Spinner size="sm" label="Loading" />
        <Skeleton variant="text" width="10rem" />
      </div>
    </Surface>
  );
}

export const Overview: Story = { render: () => <Demo /> };
export const DarkGlass: Story = { render: () => <Demo />, globals: MODES.DarkGlass };
export const DarkSolid: Story = { render: () => <Demo />, globals: MODES.DarkSolid };
export const LightGlass: Story = { render: () => <Demo />, globals: MODES.LightGlass };
export const LightSolid: Story = { render: () => <Demo />, globals: MODES.LightSolid };
