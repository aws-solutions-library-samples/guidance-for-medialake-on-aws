import type { Meta, StoryObj } from '@storybook/react';
import { ControlDropdown } from './ControlDropdown';
import { SlidersHorizontal, ArrowUpDown, Filter } from 'lucide-react';

const meta: Meta<typeof ControlDropdown> = {
  title: 'UI/ControlDropdown',
  component: ControlDropdown,
  parameters: {
    layout: 'centered',
  },
  tags: ['autodocs'],
  argTypes: {
    placement: {
      control: 'select',
      options: ['bottom', 'bottom-start', 'bottom-end'],
    },
  },
};

export default meta;
type Story = StoryObj<typeof meta>;

const sortItems = [
  { key: 'name-asc', label: 'Name (A-Z)' },
  { key: 'name-desc', label: 'Name (Z-A)' },
  { key: 'date-newest', label: 'Date (Newest)' },
  { key: 'date-oldest', label: 'Date (Oldest)' },
  { key: 'size-largest', label: 'Size (Largest)' },
  { key: 'size-smallest', label: 'Size (Smallest)' },
];

export const SortDropdown: Story = {
  args: {
    icon: <ArrowUpDown className="w-4 h-4" />,
    label: 'Sort',
    items: sortItems,
    selectedKey: 'date-newest',
    onSelect: (key) => console.log('Selected:', key),
    'aria-label': 'Sort options',
  },
};

const filterItems = [
  { key: 'all', label: 'All Files' },
  { key: 'images', label: 'Images' },
  { key: 'videos', label: 'Videos' },
  { key: 'audio', label: 'Audio' },
  { key: 'documents', label: 'Documents', disabled: true },
];

export const FilterDropdown: Story = {
  args: {
    icon: <Filter className="w-4 h-4" />,
    label: 'Filter',
    items: filterItems,
    selectedKey: 'all',
    onSelect: (key) => console.log('Selected:', key),
    'aria-label': 'Filter options',
  },
};

export const WithDisabledItems: Story = {
  args: {
    icon: <SlidersHorizontal className="w-4 h-4" />,
    label: 'Options',
    items: [
      { key: 'edit', label: 'Edit' },
      { key: 'duplicate', label: 'Duplicate' },
      { key: 'delete', label: 'Delete', disabled: true },
    ],
    onSelect: (key) => console.log('Selected:', key),
    'aria-label': 'Options menu',
  },
};

export const IconOnly: Story = {
  args: {
    icon: <SlidersHorizontal className="w-4 h-4" />,
    items: sortItems,
    onSelect: (key) => console.log('Selected:', key),
    'aria-label': 'Settings',
  },
};

export const WithDescriptions: Story = {
  args: {
    icon: <SlidersHorizontal className="w-4 h-4" />,
    label: 'View',
    items: [
      { key: 'grid', label: 'Grid View', description: 'Display items in a grid' },
      { key: 'list', label: 'List View', description: 'Display items in a list' },
      { key: 'compact', label: 'Compact View', description: 'Condensed display' },
    ],
    selectedKey: 'grid',
    onSelect: (key) => console.log('Selected:', key),
    'aria-label': 'View options',
  },
};
