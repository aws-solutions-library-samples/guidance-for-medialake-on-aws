/**
 * Shell primitives — the top bar's centre slot, the compact session row and the launcher tile.
 *
 * Each has four fixed stories, one per mode: light and dark, glass (full effects) and solid
 * (reduced effects), set through the preview's own toolbar globals.
 */
import { useState } from 'react';
import type { Meta, StoryObj } from '@storybook/react';
import { Button } from './Button';
import type { ReactElement } from 'react';
import {
  Film,
  Inbox,
  LayoutDashboard,
  Library,
  MessagesSquare,
  Newspaper,
  Rss,
  Search,
} from 'lucide-react';
import { SessionListRow } from './SessionListRow';
import { SpaceTile, type TileAccent } from './SpaceTile';
import { Surface } from './Surface';
import { TopBarSlot, TopBarSlotOutlet, TopBarSlotProvider } from './TopBarSlot';

const meta: Meta = {
  title: 'UI/Primitives/Shell',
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

function SlotDemo() {
  return (
    <TopBarSlotProvider>
      <div className="flex h-12 items-center gap-3 rounded-lg border border-[var(--surface-border)] px-3 surface-backdrop">
        <span className="text-sm font-semibold text-[var(--color-text)]">Product</span>
        <TopBarSlotOutlet aria-label="Space controls" />
        <span className="text-xs text-[var(--color-text-secondary)]">Bell</span>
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

function RowsDemo() {
  const [selected, setSelected] = useState('b');
  const rows = [
    { id: 'a', title: 'Find interviews from last week', detail: '2 min ago' },
    { id: 'b', title: 'Clips with the new logo', detail: 'Yesterday' },
    {
      id: 'c',
      title: 'A very long session title that has to be cut off at the edge',
      detail: 'Mon',
    },
  ];
  return (
    <nav className="flex w-64 flex-col gap-0.5" aria-label="Sessions">
      {rows.map((row) => (
        <SessionListRow
          key={row.id}
          title={row.title}
          detail={row.detail}
          selected={row.id === selected}
          trailing={
            row.id === 'a' ? (
              <span className="block h-2 w-2 rounded-full bg-[var(--color-primary)]" />
            ) : undefined
          }
          onPress={() => setSelected(row.id)}
        />
      ))}
    </nav>
  );
}

export const TopBarSlotDarkGlass: Story = { render: () => <SlotDemo />, globals: MODES.DarkGlass };
export const TopBarSlotDarkSolid: Story = { render: () => <SlotDemo />, globals: MODES.DarkSolid };
export const TopBarSlotLightGlass: Story = {
  render: () => <SlotDemo />,
  globals: MODES.LightGlass,
};
export const TopBarSlotLightSolid: Story = {
  render: () => <SlotDemo />,
  globals: MODES.LightSolid,
};

export const SessionListRowDarkGlass: Story = {
  render: () => <RowsDemo />,
  globals: MODES.DarkGlass,
};
export const SessionListRowDarkSolid: Story = {
  render: () => <RowsDemo />,
  globals: MODES.DarkSolid,
};
export const SessionListRowLightGlass: Story = {
  render: () => <RowsDemo />,
  globals: MODES.LightGlass,
};
export const SessionListRowLightSolid: Story = {
  render: () => <RowsDemo />,
  globals: MODES.LightSolid,
};

const TILES: { accent: TileAccent; name: string; tagline: string; icon: ReactElement }[] = [
  { accent: 'teal', name: 'Library', tagline: 'Search, assets, collections', icon: <Library /> },
  { accent: 'amber', name: 'Review', tagline: 'Approve and reject', icon: <Inbox /> },
  {
    accent: 'violet',
    name: 'Agents',
    tagline: 'Ask, find and act in chat',
    icon: <MessagesSquare />,
  },
  { accent: 'rose', name: 'Studio', tagline: 'Cut and publish clips', icon: <Film /> },
  { accent: 'coral', name: 'Feed triage', tagline: 'Yes or no on each item', icon: <Rss /> },
  { accent: 'blue', name: 'Entities', tagline: 'People, places, topics', icon: <Search /> },
  {
    accent: 'green',
    name: 'News desk',
    tagline: 'A very long short line that has to be cut off',
    icon: <Newspaper />,
  },
  {
    accent: 'slate',
    name: 'Console',
    tagline: 'Manage assets and settings',
    icon: <LayoutDashboard />,
  },
];

function TilesDemo({ count = TILES.length }: { count?: number }) {
  const tiles = Array.from({ length: count }, (_, i) => ({
    ...TILES[i % TILES.length],
    name: i < TILES.length ? TILES[i].name : `${TILES[i % TILES.length].name} ${i + 1}`,
  }));
  return (
    <Surface className="mx-auto w-full max-w-[52.5rem] !rounded-3xl p-5">
      <ul className="grid grid-cols-2 gap-x-2 gap-y-6 sm:grid-cols-3 lg:grid-cols-5">
        {tiles.map((tile) => (
          <li key={tile.name} className="flex">
            <SpaceTile {...tile} />
          </li>
        ))}
      </ul>
    </Surface>
  );
}

export const SpaceTileDarkGlass: Story = { render: () => <TilesDemo />, globals: MODES.DarkGlass };
export const SpaceTileDarkSolid: Story = { render: () => <TilesDemo />, globals: MODES.DarkSolid };
export const SpaceTileLightGlass: Story = {
  render: () => <TilesDemo />,
  globals: MODES.LightGlass,
};
export const SpaceTileLightSolid: Story = {
  render: () => <TilesDemo />,
  globals: MODES.LightSolid,
};

export const SpaceTileTenDark: Story = {
  render: () => <TilesDemo count={10} />,
  globals: MODES.DarkGlass,
};
export const SpaceTileTenLight: Story = {
  render: () => <TilesDemo count={10} />,
  globals: MODES.LightGlass,
};
