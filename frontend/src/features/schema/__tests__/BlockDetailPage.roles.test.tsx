/**
 * The block page hands each panel what the caller's role allows: viewer reads; editor
 * authors; admin also deletes and governs; a system block is read-only to a tenant.
 */
import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import type { ReactNode } from 'react';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('@/shared/components/layout', () => ({
  PageHeader: ({ actions }: { actions?: ReactNode }) => <div data-testid="header">{actions}</div>,
}));

const { block } = vi.hoisted(() => ({ block: { current: {} as Record<string, unknown> } }));
vi.mock('../api', () => ({
  useSchemaBlock: () => ({ isLoading: false, data: block.current }),
  useBlockVersions: () => ({ isLoading: false, data: [] }),
  useBlockDraft: () => ({ isLoading: false, data: null, dataUpdatedAt: 0 }),
}));
const flags = (props: Record<string, unknown>) =>
  Object.entries(props)
    .filter(([, value]) => typeof value === 'boolean')
    .map(([key, value]) => `${key}=${value}`)
    .join(' ');
vi.mock('../components/DraftEditor', () => ({
  DraftEditor: (p: Record<string, unknown>) => <p>draft {flags(p)}</p>,
}));
vi.mock('../components/SettingsPanel', () => ({
  SettingsPanel: (p: Record<string, unknown>) => <p>settings {flags(p)}</p>,
}));
vi.mock('../components/VersionsPanel', () => ({
  VersionsPanel: (p: Record<string, unknown>) => <p>versions {flags(p)}</p>,
}));
vi.mock('../components/IndexStatePanel', () => ({
  IndexStatePanel: () => <p>index</p>,
}));
vi.mock('../components/BlockActions', () => ({
  BlockActions: (p: Record<string, unknown>) => <p>actions {flags(p)}</p>,
}));

import { AbilityContext, createAbilityFor } from '@/authorization/ability';
import { createUser } from '@/authorization/__tests__/fixtures';
import { BlockDetailPage } from '../BlockDetailPage';

const EDITOR = [
  'schemas:read',
  'schemas:create',
  'schemas:update',
  'schemas:publish',
  'schemas:deprecate',
  'schemas:archive',
];

function renderAs(scopes: string[], origin = 'tenant') {
  block.current = {
    blockId: 'blk-1',
    namespace: 'acme.editorial',
    scope: 'asset',
    plane: 'asset',
    origin,
    status: 'active',
    latestMajor: 0,
  };
  render(
    <AbilityContext.Provider value={createAbilityFor(createUser({ scopes }))}>
      <BlockDetailPage blockId="blk-1" />
    </AbilityContext.Provider>
  );
}

describe('BlockDetailPage roles', () => {
  it('a viewer gets read-only panels and no actions', () => {
    renderAs(['schemas:read']);
    expect(
      screen.getByText('draft canEdit=false canPublish=false canChangeDisplay=false showGrip=false')
    ).toBeInTheDocument();
    expect(
      screen.getByText('actions canCopy=false canDelete=false published=false')
    ).toBeInTheDocument();
  });

  it('an editor authors and copies but does not delete or govern', () => {
    renderAs(EDITOR);
    expect(
      screen.getByText('draft canEdit=true canPublish=true canChangeDisplay=true showGrip=true')
    ).toBeInTheDocument();
    expect(
      screen.getByText('actions canCopy=true canDelete=false published=false')
    ).toBeInTheDocument();
  });

  it('an admin also deletes', () => {
    renderAs(['*:*']);
    expect(
      screen.getByText('actions canCopy=true canDelete=true published=false')
    ).toBeInTheDocument();
  });

  it('a tenant admin reads a system block and may only copy it', () => {
    renderAs(['*:*'], 'system');
    expect(
      screen.getByText('draft canEdit=false canPublish=false canChangeDisplay=false showGrip=true')
    ).toBeInTheDocument();
    expect(
      screen.getByText('actions canCopy=true canDelete=false published=false')
    ).toBeInTheDocument();
    expect(screen.getByText('BLOCKS.SYSTEM_READ_ONLY')).toBeInTheDocument();
  });
});
