/** The shared tool picker: grouped by server, searchable. */
import { describe, it, expect, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (k: string, o?: Record<string, unknown>) =>
      o && Object.keys(o).filter((x) => x !== 'defaultValue').length
        ? `${k}:${Object.entries(o)
            .filter(([x]) => x !== 'defaultValue')
            .map(([, v]) => String(v))
            .join(',')}`
        : k,
  }),
}));

import { ToolPicker } from '../components/ToolPicker';
import { groupTools } from '../components/toolGroups';

const TOOLS = [
  {
    id: 'medialake-api___search_assets',
    serverId: 'medialake-api',
    name: 'search_assets',
    description: 'Find assets',
    status: 'active',
  },
  {
    id: 'medialake-api___get_asset',
    serverId: 'medialake-api',
    name: 'get_asset',
    description: 'Read one asset',
    status: 'active',
  },
  {
    id: 'srv-a___delete_note',
    serverId: 'srv-a',
    name: 'delete_note',
    description: 'Delete a note',
    status: 'active',
  },
  {
    id: 'srv-b___delete_note',
    serverId: 'srv-b',
    name: 'delete_note',
    description: 'Remove a note',
    status: 'active',
  },
  { id: 'srv-c___old', serverId: 'srv-c', name: 'old_tool', status: 'retired' },
] as const;
const SERVERS = [
  { id: 'srv-a', displayName: 'Notes (team)', ownerScope: 'team' },
  { id: 'srv-b', displayName: 'Notes (tenant)', ownerScope: 'tenant' },
  { id: 'srv-c', displayName: 'Gone', ownerScope: 'tenant' },
] as const;

function Harness({ initial = [] as string[] }) {
  const [value, setValue] = useState<string[]>(initial);
  return (
    <>
      <ToolPicker
        label="Requested tools"
        tools={TOOLS as never}
        servers={SERVERS as never}
        value={value}
        onChange={setValue}
      />
      <output data-testid="value">{value.join(',')}</output>
    </>
  );
}

describe('groupTools', () => {
  it('groups active tools by server: Media Lake first, then tenant, team, personal', () => {
    const groups = groupTools(TOOLS as never, SERVERS as never);
    expect(groups.map((g) => g.label)).toEqual([
      'TOOLS.MEDIA_LAKE',
      'Notes (tenant)',
      'Notes (team)',
    ]);
    expect(groups[0].tools.map((t) => t.name)).toEqual(['get_asset', 'search_assets']);
  });
});

describe('ToolPicker', () => {
  it('tells same-named tools apart by their server and selects by id', async () => {
    render(<Harness />);
    const team = screen.getByRole('group', { name: 'Notes (team)' });
    await userEvent.click(within(team).getByRole('checkbox', { name: /delete_note/ }));
    expect(screen.getByTestId('value')).toHaveTextContent('srv-a___delete_note');
    expect(screen.getByText('TOOLS.SELECTED:1')).toBeInTheDocument();
  });

  it('shows each tool description and leaves retired tools out', () => {
    render(<Harness />);
    expect(screen.getByText('Find assets')).toBeInTheDocument();
    expect(screen.queryByText('old_tool')).toBeNull();
  });

  it('filters on name and description', async () => {
    render(<Harness />);
    await userEvent.type(screen.getByRole('searchbox', { name: 'TOOLS.SEARCH' }), 'note');
    expect(screen.queryByText('search_assets')).toBeNull();
    expect(screen.getAllByText('delete_note')).toHaveLength(2);
    await userEvent.clear(screen.getByRole('searchbox', { name: 'TOOLS.SEARCH' }));
    await userEvent.type(screen.getByRole('searchbox', { name: 'TOOLS.SEARCH' }), 'one asset');
    expect(screen.getByText('get_asset')).toBeInTheDocument();
    expect(screen.queryByText('search_assets')).toBeNull();
  });

  it('shows only the selection when asked', async () => {
    render(<Harness initial={['medialake-api___get_asset']} />);
    await userEvent.click(screen.getByRole('checkbox', { name: 'TOOLS.SELECTED_ONLY' }));
    expect(screen.getByText('get_asset')).toBeInTheDocument();
    expect(screen.queryByText('search_assets')).toBeNull();
  });

  it('keeps a selected tool that is no longer available, marked, and lets it be removed', async () => {
    render(<Harness initial={['srv-c___old', 'medialake-api___get_asset']} />);
    const gone = screen.getByRole('listitem', { name: /old_tool/ });
    expect(within(gone).getByText('TOOLS.UNAVAILABLE')).toBeInTheDocument();
    await userEvent.click(within(gone).getByRole('button', { name: 'TOOLS.REMOVE:old_tool' }));
    expect(screen.getByTestId('value')).toHaveTextContent(/^medialake-api___get_asset$/);
  });
});
