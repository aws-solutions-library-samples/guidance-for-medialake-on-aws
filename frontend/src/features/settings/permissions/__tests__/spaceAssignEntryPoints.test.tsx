/**
 * The ways into the Assign screen: the left-menu entry, the Settings card and the route. Each is
 * tested so that removing it, or opening it to everyone, fails here.
 */
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import type { ReactNode } from 'react';
import { render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { clearSpacesFlag, setSpacesFlag, WithSpacesFlag } from '@/test/spacesFlag';

const gate = vi.hoisted(() => ({ props: null as null | { action: string; subject: string } }));

vi.mock('@/authorization', () => ({
  RequirePermission: ({
    action,
    subject,
    children,
  }: {
    action: string;
    subject: string;
    children: ReactNode;
  }) => {
    gate.props = { action, subject };
    return <div data-testid="gate">{children}</div>;
  },
}));
vi.mock('@/features/settings/permissions/components/SpaceAssignScreen', () => ({
  SpaceAssignScreen: () => <div data-testid="assign-screen" />,
}));

import { Route } from '@/routes/_layout/settings/spaces';

const SRC = join(dirname(fileURLToPath(import.meta.url)), '../../../..');
const read = (path: string) => readFileSync(join(SRC, path), 'utf8');

/** The object literal that holds `needle`, from the nearest `{` before it to its `}`. */
function entryAround(source: string, needle: string): string {
  const at = source.indexOf(needle);
  expect(at).toBeGreaterThan(-1);
  return source.slice(source.lastIndexOf('{', at), source.indexOf('}', at + needle.length) + 1);
}

describe('the route', () => {
  beforeEach(() => setSpacesFlag(true));
  afterEach(clearSpacesFlag);

  // The screen is lazy and only drawn with the `spaces` release flag on.
  it('shows the screen inside a read-Permission gate', async () => {
    const Component = (Route as unknown as { options: { component: () => ReactNode } }).options
      .component;
    render(
      <WithSpacesFlag>
        <Component />
      </WithSpacesFlag>
    );
    const screenEl = await screen.findByTestId('assign-screen');
    expect(gate.props).toEqual({ action: 'read', subject: 'Permission' });
    expect(screen.getByTestId('gate').contains(screenEl)).toBe(true);
  });
});

describe('the left-menu entry', () => {
  const entry = entryAround(
    read('shared/components/layout/LeftMenuSidebar.tsx'),
    "'/settings/spaces'"
  );

  it('exists, labelled by the screen title, and is gated like the route', () => {
    expect(entry).toContain("labelKey: 'common:SPACES.ASSIGN_TITLE'");
    expect(entry).toMatch(/permission:\s*\{\s*action:\s*'read',\s*subject:\s*'Permission'\s*\}/);
  });
});

describe('the Settings card', () => {
  const entry = entryAround(read('routes/_layout/settings/index.tsx'), "'/settings/spaces'");

  it('exists, labelled by the screen title, and is gated like the route', () => {
    expect(entry).toContain("label: 'common:SPACES.ASSIGN_TITLE'");
    expect(entry).toMatch(/permission:\s*\{\s*action:\s*'read',\s*subject:\s*'Permission'\s*\}/);
  });
});
