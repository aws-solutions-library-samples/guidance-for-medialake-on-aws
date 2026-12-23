/**
 * Spaces SDK, shell: the Space's identity and navigation, its strings and its stored
 * preferences. The shell normally supplies the Space; the story supplies a made-up one and
 * answers the preference calls from fixtures, so no API is called.
 */
import { useState } from 'react';
import type { Meta, StoryObj } from '@storybook/react';
import {
  useSpace,
  useSpacePreference,
  useSpacePreferences,
  useSpaceT,
  useSpaceTitle,
} from '@medialake/spaces-sdk/shell';
import { Button, Surface } from '@medialake/spaces-sdk/ui';
import { SpaceContext, type SpaceContextValue } from '@/features/spaces/context';
import { registerSpaceStrings } from '@/features/spaces/strings';
import { StoryHost } from './StoryHost';
import { MODES } from './modes';

const meta: Meta = {
  title: 'Spaces SDK/Shell/Space hooks',
  tags: ['autodocs'],
  parameters: {
    layout: 'padded',
    docs: {
      description: {
        component:
          '`useSpace()`, `useSpaceT()`, `useSpacePreference(key)`, `useSpacePreferences(prefix)` and ' +
          '`useSpaceTitle(title)`. The preference hooks bind the active Space id themselves: a Space ' +
          'cannot name another. `useSpaceTitle` names the Space’s row in the user’s recent sessions; ' +
          'the value stays in memory and the shell saves the place.',
      },
    },
  },
};
export default meta;
type Story = StoryObj;

registerSpaceStrings('story', { en: { HELLO: 'Hello from the story Space' } });

const manifest: SpaceContextValue['manifest'] = {
  id: 'story',
  name: 'Story',
  icon: 'Sparkles',
  description: 'A made-up Space for the gallery',
  version: '1.0.0',
  entry: 'src/index.tsx',
  scopes: [],
  handles: [],
  example: true,
  accent: 'teal',
  tagline: 'Gallery only',
};

function Inside() {
  const { id, subpath, navigate, missingScopes } = useSpace();
  const t = useSpaceT();
  const density = useSpacePreference<string>('density');
  const all = useSpacePreferences<string>('');
  // Names this Space's row in the user's recent sessions; kept in memory, written by the shell.
  useSpaceTitle(`Story: ${subpath || 'home'}`);
  return (
    <Surface
      variant="card"
      className="flex w-96 flex-col gap-2 p-4 text-sm text-[var(--color-text)]"
    >
      <p>{t('HELLO')}</p>
      <p>
        Space <b>{id}</b>, path “{subpath || '/'}”, {missingScopes.length} missing scopes
      </p>
      <Button size="sm" onPress={() => navigate('details')}>
        Go to details
      </Button>
      <p>Density: {density.isLoading ? 'loading' : (density.value ?? 'not set')}</p>
      <Button size="sm" variant="outline" onPress={() => void density.set('compact')}>
        Set compact
      </Button>
      <p>Stored items: {all.items ? all.items.length : '…'}</p>
    </Surface>
  );
}

function Demo() {
  const [subpath, setSubpath] = useState('');
  const value: SpaceContextValue = {
    id: 'story',
    manifest,
    subpath,
    missingScopes: [],
    navigate: setSubpath,
  };
  return (
    <StoryHost
      responses={[
        {
          match: /^GET \/v1\/me\/spaces\/story\/prefs\/density/,
          data: { key: 'density', value: 'comfortable' },
        },
        { match: /^PUT \/v1\/me\/spaces\/story\/prefs\//, data: {} },
        {
          match: /^GET \/v1\/me\/spaces\/story\/prefs\?/,
          data: {
            items: [{ key: 'density', value: 'comfortable' }],
            pagination: { hasMore: false, nextCursor: null },
          },
        },
      ]}
    >
      <SpaceContext.Provider value={value}>
        <Inside />
      </SpaceContext.Provider>
    </StoryHost>
  );
}

export const Overview: Story = { render: () => <Demo /> };
export const DarkGlass: Story = { render: () => <Demo />, globals: MODES.DarkGlass };
export const DarkSolid: Story = { render: () => <Demo />, globals: MODES.DarkSolid };
export const LightGlass: Story = { render: () => <Demo />, globals: MODES.LightGlass };
export const LightSolid: Story = { render: () => <Demo />, globals: MODES.LightSolid };
