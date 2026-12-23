/**
 * The five SDK entry points: the phase 1 export list (design.md "Phase 1 exports"), the path
 * aliases that make them importable, and the rule that the application never imports them.
 */
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { ENTRY_POINTS, FRONTEND_DIR, allExports } from './sdkSurface';

const EXPECTED = {
  ui: [
    'Avatar',
    'Badge',
    'Button',
    'ButtonGroup',
    'Checkbox',
    'Chip',
    'Dialog',
    'Input',
    'Label',
    'Menu',
    'MenuItem',
    'MenuSeparator',
    'ProgressBar',
    'Select',
    'SelectItem',
    'Separator',
    'Skeleton',
    'Spinner',
    'Surface',
    'Switch',
    'Tab',
    'TabList',
    'TabPanel',
    'TabStrip',
    'Tabs',
    'TextArea',
    'TextField',
    'ToggleButton',
    'Toolbar',
    'Tooltip',
    'toast',
  ],
  media: [
    'AssetCard',
    'CardConfigProvider',
    'CardGridSkeleton',
    'CollectionCard',
    'CommentsPanel',
    'CompactAssetCard',
    'EntityCard',
    'OmakaseAudioPlayer',
    'OmakaseVideoPlayer',
    'VirtualCardGrid',
    'useOmakasePlayer',
  ],
  data: [
    'ApiError',
    'Can',
    'PermissionGate',
    'api',
    'createResourceHooks',
    'useAsset',
    'useAssetBrowse',
    'useCollection',
    'useCollectionItems',
    'useCollections',
    'useContentSearch',
    'useEntities',
    'useEntity',
    'usePermission',
    'useRealtimeChannel',
  ],
  shell: [
    'TopBarSlot',
    'openIn',
    'useSpace',
    'useSpacePreference',
    'useSpacePreferences',
    'useSpaceT',
    'useSpaceTitle',
  ],
  agents: ['AssetBinAgentTools', 'AssetBinPanel', 'BinToggleButton', 'ChatPanel'],
} as const;

describe('Spaces SDK entry points', () => {
  const found = allExports();

  it.each(ENTRY_POINTS)('%s exports the phase 1 list and nothing else', (entry) => {
    expect(found[entry]).toEqual([...EXPECTED[entry]].sort());
  });

  it('leaves out what phase 1 leaves out', () => {
    const all = Object.values(found).flat();
    expect(all.filter((n) => /^(useCreate|useDelete|useUpdate|useBulk|useShare)/.test(n))).toEqual(
      []
    );
    expect(all.filter((n) => /timeline/i.test(n))).toEqual([]);
  });

  it('has no star, namespace or default export that would hide names from the story check', () => {
    expect(
      Object.values(found)
        .flat()
        .filter((n) => n.startsWith('* ') || n === 'default')
    ).toEqual([]);
  });
});

describe('Spaces SDK aliases', () => {
  const read = (path: string) => readFileSync(join(FRONTEND_DIR, path), 'utf8');
  const named = (text: string) =>
    new Set([...text.matchAll(/@medialake\/spaces-sdk\/([^'"\s,\]]+)/g)].map((m) => m[1]));
  // `vite.config.ts` and `.storybook/main.ts` name the five in one pattern.
  const patternNames = (text: string) =>
    new Set((/spaces-sdk\\\/\(([^)]*)\)/.exec(text)?.[1] ?? '').split('|').filter(Boolean));

  it('tsconfig paths and vitest list the five entry points', () => {
    for (const file of ['tsconfig.json', 'vitest.config.ts']) {
      expect([...named(read(file))].sort(), file).toEqual([...ENTRY_POINTS].sort());
    }
  });

  it('vite and Storybook match exactly the five', () => {
    for (const file of ['vite.config.ts', '.storybook/main.ts']) {
      expect([...patternNames(read(file))].sort(), file).toEqual([...ENTRY_POINTS].sort());
    }
  });
});

describe('Spaces SDK entry points load through their aliases', () => {
  it.each(ENTRY_POINTS)(
    '@medialake/spaces-sdk/%s exports every listed name',
    async (entry) => {
      const mod = (await import(/* @vite-ignore */ `@medialake/spaces-sdk/${entry}`)) as Record<
        string,
        unknown
      >;
      for (const name of EXPECTED[entry]) expect(mod[name], `${entry}.${name}`).toBeDefined();
    },
    60_000
  );
});
