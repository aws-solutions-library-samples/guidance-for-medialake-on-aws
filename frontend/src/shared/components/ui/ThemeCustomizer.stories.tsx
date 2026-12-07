import type { Meta, StoryObj } from '@storybook/react';
import { ThemeCustomizer } from './ThemeCustomizer';

const meta: Meta<typeof ThemeCustomizer> = {
  title: 'UI/ThemeCustomizer',
  component: ThemeCustomizer,
  parameters: {
    layout: 'centered',
  },
  tags: ['autodocs'],
};

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {
  args: {
    isOpen: true,
  },
};

export const InPanel: Story = {
  args: {
    isOpen: true,
    className: 'w-[400px]',
  },
  decorators: [
    (Story) => (
      <div className="p-4 bg-background min-h-[600px]">
        <Story />
      </div>
    ),
  ],
};
