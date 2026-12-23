/**
 * The team list of the assignment panel, read through the real hook against the shape the server
 * answers: `GET permissions/<set>/teams` returns `{ data: { permissionSetId, teams: string[] } }`
 * (bare team ids). Only the network and the team picker's own list are stubbed.
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const { get } = vi.hoisted(() => ({ get: vi.fn() }));

vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, get } };
});

vi.mock('@/features/settings/teams/api', () => ({
  useTeams: () => ({
    data: [
      { teamId: 'tm-1', name: 'QA seed team' },
      { teamId: 'tm-2', name: 'Editors' },
    ],
    isError: false,
  }),
}));

import { TeamAssignmentPanel } from '../TeamAssignmentPanel';

let bySet: Record<string, string[]> = {};

const assignedList = () => screen.findByRole('list');

function renderPanel(setId: string) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <TeamAssignmentPanel permissionSetId={setId} />
    </QueryClientProvider>
  );
}

beforeEach(() => {
  bySet = {};
  get.mockReset();
  get.mockImplementation(async (path: string) => {
    const m = /^permissions\/([^/]+)\/teams$/.exec(path);
    if (!m) throw new Error(`unexpected GET ${path}`);
    return { data: { permissionSetId: m[1], teams: bySet[m[1]] ?? [] } };
  });
});

describe('team assignment list', () => {
  it('lists an assigned team by its name, with a remove control', async () => {
    bySet = { 'set-a': ['tm-1'] };
    renderPanel('set-a');
    const list = within(await assignedList());
    expect(list.getByText('QA seed team')).toBeTruthy();
    expect(list.getAllByRole('button')).toHaveLength(1);
    expect(screen.queryByText('No teams assigned')).toBeNull();
  });

  it('lists the team under each of two sets it is assigned to', async () => {
    bySet = { 'set-a': ['tm-1'], 'set-b': ['tm-1', 'tm-2'] };
    const b = renderPanel('set-b');
    const listB = within(await assignedList());
    expect(listB.getByText('Editors')).toBeTruthy();
    expect(listB.getByText('QA seed team')).toBeTruthy();
    b.unmount();
    renderPanel('set-a');
    const listA = within(await assignedList());
    expect(listA.getByText('QA seed team')).toBeTruthy();
    expect(listA.queryByText('Editors')).toBeNull();
  });

  it('says none when the set has no team', async () => {
    renderPanel('set-a');
    expect(await screen.findByText('No teams assigned')).toBeTruthy();
  });
});
