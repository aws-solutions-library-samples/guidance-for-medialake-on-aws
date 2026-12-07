import type { Meta, StoryObj } from '@storybook/react';
import { ThemeBackground } from './ThemeBackground';

const meta: Meta<typeof ThemeBackground> = {
  title: 'Effects/ThemeBackground',
  component: ThemeBackground,
  parameters: {
    layout: 'fullscreen',
  },
  tags: ['autodocs'],
  decorators: [
    (Story) => (
      <div className="w-full h-screen relative">
        <Story />
        <div className="absolute inset-0 flex items-center justify-center">
          <div className="bg-surface/80 backdrop-blur-md p-8 rounded-xl border border-[var(--surface-border)]">
            <h1 className="text-2xl font-bold text-text">Theme Background Demo</h1>
            <p className="text-text-secondary mt-2">Content overlaid on the background</p>
          </div>
        </div>
      </div>
    ),
  ],
};

export default meta;
type Story = StoryObj<typeof meta>;

export const Aurora: Story = {
  args: {
    theme: 'aurora',
  },
};

export const Neon: Story = {
  args: {
    theme: 'neon',
  },
};

export const Waves: Story = {
  args: {
    theme: 'waves',
  },
};

export const Silk: Story = {
  args: {
    theme: 'silk',
  },
};

export const Frost: Story = {
  args: {
    theme: 'frost',
  },
};

export const Obsidian: Story = {
  args: {
    theme: 'obsidian',
  },
};

export const Classic: Story = {
  args: {
    theme: 'classic',
  },
};

export const Slate: Story = {
  args: {
    theme: 'slate',
  },
};

export const Brutalist: Story = {
  args: {
    theme: 'brutalist',
  },
};

export const FromContext: Story = {
  args: {},
  name: 'Uses Theme from Context',
};
