/**
 * Platform → Release flags. The real route component is rendered: `createFileRoute` is
 * stubbed so `.component` is reachable, as in
 * `features/config/__tests__/tenantDefaultsRoute.test.tsx`.
 */
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

interface Entry {
  key: string;
  value: boolean;
  reason: 'STATIC' | 'DEFAULT';
  variant: 'on' | 'off';
  metadata: { default: boolean; owner: string; removeBy: string; description: string };
}

const mockMutate = vi.fn();
const state = vi.hoisted(() => ({
  list: {
    data: undefined as { flags: unknown[] } | undefined,
    isLoading: false,
    isError: false,
  },
  pending: false,
  writeFailed: false,
}));

vi.mock('@tanstack/react-router', () => ({
  createFileRoute: () => (options: Record<string, unknown>) => ({ ...options }),
}));
vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('@/features/release-flags', () => ({
  useReleaseFlagList: () => state.list,
  useUpdateReleaseFlags: () => ({
    mutate: mockMutate,
    isPending: state.pending,
    isError: state.writeFailed,
  }),
}));

import { Route } from '@/routes/_layout/platform/release-flags';

const RouteComponent = (Route as unknown as { component: () => React.ReactElement }).component;

function entry(
  key: string,
  over: Partial<Entry> & { removeBy?: string; owner?: string } = {}
): Entry {
  const { removeBy = '2099-12-31', owner = 'raverrr', ...rest } = over;
  return {
    key,
    value: false,
    reason: 'DEFAULT',
    variant: 'off',
    metadata: { default: false, owner, removeBy, description: `About ${key}` },
    ...rest,
  };
}

function rowOf(key: string): HTMLElement {
  return screen.getByRole('listitem', { name: key });
}

beforeEach(() => {
  mockMutate.mockReset();
  state.pending = false;
  state.writeFailed = false;
  state.list = { data: { flags: [] }, isLoading: false, isError: false };
});

describe('release flags route', () => {
  it('shows one row per flag with its description, owner, remove-by date and default', () => {
    state.list.data = {
      flags: [
        entry('alpha-flag', { owner: 'team-a', removeBy: '2099-03-31' }),
        entry('beta-flag', { value: true, variant: 'on' }),
      ],
    };
    render(<RouteComponent />);

    expect(screen.getAllByRole('listitem')).toHaveLength(2);
    const row = within(rowOf('alpha-flag'));
    expect(row.getByText('alpha-flag')).toBeInTheDocument();
    expect(row.getByText('About alpha-flag')).toBeInTheDocument();
    expect(row.getByText('team-a')).toBeInTheDocument();
    expect(row.getByText('2099-03-31')).toBeInTheDocument();
  });

  it('shows the current value on the switch', () => {
    state.list.data = {
      flags: [entry('is-on', { value: true, variant: 'on' }), entry('is-off')],
    };
    render(<RouteComponent />);

    expect(screen.getByRole('switch', { name: 'is-on' })).toBeChecked();
    expect(screen.getByRole('switch', { name: 'is-off' })).not.toBeChecked();
  });

  it('sends the flipped value for just that flag', async () => {
    state.list.data = { flags: [entry('alpha-flag'), entry('beta-flag')] };
    render(<RouteComponent />);

    await userEvent.setup().click(screen.getByRole('switch', { name: 'alpha-flag' }));

    expect(mockMutate).toHaveBeenCalledWith({ flags: { 'alpha-flag': true } });
  });

  it('sends false when a switch that is on is flipped', async () => {
    state.list.data = { flags: [entry('alpha-flag', { value: true, variant: 'on' })] };
    render(<RouteComponent />);

    await userEvent.setup().click(screen.getByRole('switch', { name: 'alpha-flag' }));

    expect(mockMutate).toHaveBeenCalledWith({ flags: { 'alpha-flag': false } });
  });

  it('offers "Reset to default" only for a flag with a stored value, and sends null', async () => {
    state.list.data = {
      flags: [
        entry('stored-flag', { value: true, variant: 'on', reason: 'STATIC' }),
        entry('default-flag'),
      ],
    };
    render(<RouteComponent />);

    expect(within(rowOf('default-flag')).queryByRole('button')).not.toBeInTheDocument();
    const reset = within(rowOf('stored-flag')).getByRole('button');
    expect(reset).toHaveTextContent('RELEASE_FLAGS.RESET');

    await userEvent.setup().click(reset);

    expect(mockMutate).toHaveBeenCalledWith({ flags: { 'stored-flag': null } });
  });

  it('says whether the value is stored or the default', () => {
    state.list.data = {
      flags: [entry('stored-flag', { reason: 'STATIC' }), entry('default-flag')],
    };
    render(<RouteComponent />);

    expect(
      within(rowOf('stored-flag')).getByText('RELEASE_FLAGS.SOURCE_STORED')
    ).toBeInTheDocument();
    expect(
      within(rowOf('default-flag')).getByText('RELEASE_FLAGS.SOURCE_DEFAULT')
    ).toBeInTheDocument();
  });

  it('marks a remove-by date in the past as overdue, and a future one not', () => {
    state.list.data = {
      flags: [
        entry('old-flag', { removeBy: '2020-01-01' }),
        entry('new-flag', { removeBy: '2099-01-01' }),
      ],
    };
    render(<RouteComponent />);

    expect(within(rowOf('old-flag')).getByText('RELEASE_FLAGS.OVERDUE')).toBeInTheDocument();
    expect(within(rowOf('new-flag')).queryByText('RELEASE_FLAGS.OVERDUE')).not.toBeInTheDocument();
  });

  it('shows the date as written, with no time zone shift', () => {
    state.list.data = { flags: [entry('alpha-flag', { removeBy: '2099-01-01' })] };
    render(<RouteComponent />);

    expect(screen.getByText('2099-01-01')).toBeInTheDocument();
  });

  it('shows an empty state when the catalog has no flags', () => {
    state.list.data = { flags: [] };
    render(<RouteComponent />);

    expect(screen.getByText('RELEASE_FLAGS.EMPTY')).toBeInTheDocument();
    expect(screen.queryAllByRole('switch')).toHaveLength(0);
  });

  it('shows a loading state with no switches', () => {
    state.list = { data: undefined, isLoading: true, isError: false };
    render(<RouteComponent />);

    expect(screen.getByText('common:STATUS.LOADING')).toBeInTheDocument();
    expect(screen.queryAllByRole('switch')).toHaveLength(0);
  });

  it('shows a warning and no switches when the read failed', () => {
    state.list = { data: undefined, isLoading: false, isError: true };
    render(<RouteComponent />);

    expect(screen.getByText('RELEASE_FLAGS.UNAVAILABLE')).toBeInTheDocument();
    expect(screen.queryAllByRole('switch')).toHaveLength(0);
    expect(screen.queryByText('RELEASE_FLAGS.EMPTY')).not.toBeInTheDocument();
  });

  it('shows a warning, not live switches, when a refetch fails over stale data', () => {
    state.list = { data: { flags: [entry('alpha-flag')] }, isLoading: false, isError: true };
    render(<RouteComponent />);

    expect(screen.getByText('RELEASE_FLAGS.UNAVAILABLE')).toBeInTheDocument();
    expect(screen.queryAllByRole('switch')).toHaveLength(0);
  });

  it('says the change was not saved when a write fails', () => {
    // The server refuses a flip it cannot record (503) and puts the flag back. Without a
    // message the switch would just stay where it was, with no word on why.
    state.writeFailed = true;
    state.list.data = { flags: [entry('alpha-flag')] };
    render(<RouteComponent />);

    expect(screen.getByRole('alert')).toHaveTextContent('RELEASE_FLAGS.SAVE_ERROR');
    expect(screen.getByRole('switch', { name: 'alpha-flag' })).toBeEnabled();
  });

  it('shows no such message while writes succeed', () => {
    state.list.data = { flags: [entry('alpha-flag')] };
    render(<RouteComponent />);

    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('disables the switches while a write is in flight', () => {
    state.pending = true;
    state.list.data = { flags: [entry('alpha-flag')] };
    render(<RouteComponent />);

    expect(screen.getByRole('switch', { name: 'alpha-flag' })).toBeDisabled();
  });

  it('renders a flag name or description as text, never as markup', () => {
    state.list.data = {
      flags: [
        {
          ...entry('markup-flag'),
          metadata: {
            default: false,
            owner: 'o',
            removeBy: '2099-01-01',
            description: '<img src=x onerror=alert(1)>',
          },
        },
      ],
    };
    const { container } = render(<RouteComponent />);

    expect(screen.getByText('<img src=x onerror=alert(1)>')).toBeInTheDocument();
    expect(container.querySelector('img')).toBeNull();
  });
});
