/**
 * Spaces SDK, shell: `openIn(spaceId, resource)`. A Space hands a resource to another Space
 * ("Open in Library"); the shell's resolver decides where it opens. The story binds `openIn`
 * to a made-up shell (two Spaces, no router) and shows the address it would open.
 */
import { useEffect, useState } from 'react';
import { QueryClient } from '@tanstack/react-query';
import type { Meta, StoryObj } from '@storybook/react';
import { openIn } from '@medialake/spaces-sdk/shell';
import { Button, Surface } from '@medialake/spaces-sdk/ui';
import { bindOpenIn } from '@/features/spaces/openIn';
import { createSpaceRegistry } from '@/features/spaces/registry';
import type { SpaceManifest } from '@/features/spaces/types';
import { MODES } from './modes';

const meta: Meta = {
  title: 'Spaces SDK/Shell/openIn',
  tags: ['autodocs'],
  parameters: {
    layout: 'padded',
    docs: {
      description: {
        component:
          '`openIn(spaceId, resource)` opens an asset, collection or entity in the named Space ' +
          'when the user can open it and it handles that kind. Otherwise it opens where a link ' +
          'to that resource would: the last-used Space that handles it, else Library, else Console.',
      },
    },
  },
};
export default meta;
type Story = StoryObj;

const manifest = (id: string, route: string): SpaceManifest => ({
  id,
  name: id,
  icon: 'Sparkles',
  description: 'd',
  version: '1.0.0',
  entry: 'src/index.tsx',
  scopes: [],
  handles: [{ kind: 'asset', route }],
  example: false,
  accent: 'teal',
  tagline: '',
});
const manifests = [
  manifest('library', '/s/library/assets/$assetId'),
  manifest('console', '/assets/$assetId'),
];
const registry = createSpaceRegistry(
  Object.fromEntries(
    manifests.map((m) => [
      `/src/spaces/${m.id}/src/index.tsx`,
      async () => ({ default: () => null }),
    ])
  ),
  Object.fromEntries(
    manifests.map((m) => [`/src/spaces/${m.id}/space-manifest.json`, async () => m])
  )
);

function Demo() {
  const [opened, setOpened] = useState('nothing yet');
  useEffect(
    () =>
      bindOpenIn({
        navigate: setOpened,
        scopes: ['spaces.library:open', 'spaces.console:open'],
        registry,
        queryClient: new QueryClient(),
      }),
    []
  );
  return (
    <Surface
      variant="card"
      className="flex w-96 flex-col gap-2 p-4 text-sm text-[var(--color-text)]"
    >
      <Button size="sm" onPress={() => void openIn('library', { kind: 'asset', id: 'a1' })}>
        Open asset a1 in Library
      </Button>
      <Button
        size="sm"
        variant="outline"
        onPress={() => void openIn('photos', { kind: 'asset', id: 'a1' })}
      >
        Open asset a1 in a Space that is not there
      </Button>
      <p>Opened: {opened}</p>
    </Surface>
  );
}

export const Overview: Story = { render: () => <Demo /> };
export const DarkGlass: Story = { render: () => <Demo />, globals: MODES.DarkGlass };
export const DarkSolid: Story = { render: () => <Demo />, globals: MODES.DarkSolid };
export const LightGlass: Story = { render: () => <Demo />, globals: MODES.LightGlass };
export const LightSolid: Story = { render: () => <Demo />, globals: MODES.LightSolid };
