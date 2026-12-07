/**
 * RuntimeLocations — Unit Tests.
 *
 * Pins what an admin relies on: home has no actions; a satellite location can be disabled,
 * enabled, probed and decommissioned (the last only after a confirmation); attaching needs a valid
 * location ID and an active PLATFORM satellite.
 */

import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { RuntimeLocations } from '../components/RuntimeLocations';
import type { PlatformSatellite, RuntimeLocation } from '../types';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) =>
      params ? `${key}:${JSON.stringify(params)}` : key,
  }),
}));
vi.mock('@/utils/logger');
vi.mock('@tanstack/react-router', () => ({
  Link: ({
    children,
    to,
    search,
  }: {
    children: unknown;
    to: string;
    search?: Record<string, string>;
  }) => <a href={`${to}?${new URLSearchParams(search ?? {}).toString()}`}>{children as never}</a>,
}));
vi.mock('@/shared/toast', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

const state = {
  locations: [] as RuntimeLocation[],
  satellites: [] as PlatformSatellite[],
};
const attach = vi.fn();
const setEnabled = vi.fn();
const probe = vi.fn();
const decommission = vi.fn();

vi.mock('../api', () => ({
  useRuntimeLocations: () => ({ data: state.locations, isLoading: false, error: null }),
  usePlatformSatellites: () => ({ data: state.satellites, isLoading: false }),
  useAttachLocation: () => ({ mutate: attach, isPending: false }),
  useSetLocationEnabled: () => ({ mutate: setEnabled, isPending: false }),
  useProbeLocation: () => ({ mutate: probe, isPending: false }),
  useDecommissionLocation: () => ({ mutate: decommission, isPending: false }),
}));

function location(over: Partial<RuntimeLocation> = {}): RuntimeLocation {
  return {
    locationId: 'loc-euw1-test',
    kind: 'satellite',
    partition: 'aws',
    accountId: '777788889999',
    region: 'eu-west-1',
    status: 'enabled',
    enabledDrivers: [{ id: 'sagemaker-async', versionRange: '>=1 <2' }],
    networkProfile: 'managed',
    residency: { jurisdictions: ['EU'], tags: [] },
    recordVersion: 7,
    satelliteAttachment: 'attached',
    ...over,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  state.locations = [
    location({ locationId: 'home', kind: 'home', accountId: '555566667777', recordVersion: 1 }),
    location(),
  ];
  state.satellites = [
    {
      satelliteId: 'sat-1',
      accountId: '777788889999',
      region: 'eu-west-1',
      status: 'active',
      type: 'cross-account-same-region',
    },
    {
      satelliteId: 'sat-2',
      accountId: '555566667777',
      region: 'eu-central-1',
      status: 'provisioning',
      type: 'same-account',
    },
  ];
});

const rows = () => screen.getAllByTestId('location-row');

describe('RuntimeLocations', () => {
  it('lists home without actions and a satellite with its actions', () => {
    render(<RuntimeLocations />);
    const [home, sat] = rows();
    expect(within(home).queryAllByRole('button')).toHaveLength(0);
    expect(within(sat).getByText('AI_MODELS.LOCATIONS.STATUS.ENABLED')).toBeInTheDocument();
    for (const action of ['DISABLE', 'PROBE', 'DECOMMISSION']) {
      expect(
        within(sat).getByRole('button', { name: `AI_MODELS.LOCATIONS.${action}` })
      ).toBeInTheDocument();
    }
  });

  it('disables with the record version, and offers Enable once disabled', async () => {
    render(<RuntimeLocations />);
    await userEvent.click(
      within(rows()[1]).getByRole('button', { name: 'AI_MODELS.LOCATIONS.DISABLE' })
    );
    expect(setEnabled).toHaveBeenCalledWith(
      { location: expect.objectContaining({ recordVersion: 7 }), enabled: false },
      expect.anything()
    );
    state.locations = [location({ status: 'disabled' })];
    render(<RuntimeLocations />);
    expect(screen.getByRole('button', { name: 'AI_MODELS.LOCATIONS.ENABLE' })).toBeInTheDocument();
  });

  it('decommissions only after the confirmation', async () => {
    render(<RuntimeLocations />);
    await userEvent.click(
      within(rows()[1]).getByRole('button', { name: 'AI_MODELS.LOCATIONS.DECOMMISSION' })
    );
    expect(decommission).not.toHaveBeenCalled();
    const dialog = screen.getByTestId('locations-confirm-decommission');
    await userEvent.click(
      within(dialog).getByRole('button', { name: 'AI_MODELS.LOCATIONS.DECOMMISSION' })
    );
    expect(decommission).toHaveBeenCalledWith('loc-euw1-test', expect.anything());
  });

  it('hides decommission and enable while a location is being removed', () => {
    state.locations = [location({ status: 'cleanup_pending' })];
    render(<RuntimeLocations />);
    const row = rows()[0];
    expect(
      within(row).queryByRole('button', { name: 'AI_MODELS.LOCATIONS.DECOMMISSION' })
    ).toBeNull();
    expect(within(row).queryByRole('button', { name: 'AI_MODELS.LOCATIONS.PROBE' })).toBeNull();
  });

  it('attaches only with a valid ID and an active satellite', async () => {
    render(<RuntimeLocations />);
    await userEvent.click(screen.getByRole('button', { name: 'AI_MODELS.LOCATIONS.ATTACH' }));
    const dialog = screen.getByTestId('locations-attach');
    const submit = within(dialog).getByRole('button', { name: 'AI_MODELS.LOCATIONS.ATTACH' });
    const options = within(dialog)
      .getAllByRole('option')
      .map((o) => o.getAttribute('value'));
    expect(options).toEqual(['', 'sat-1']); // the provisioning satellite is not offered
    await userEvent.type(within(dialog).getByRole('textbox'), 'Bad ID');
    await userEvent.selectOptions(within(dialog).getByRole('combobox'), 'sat-1');
    expect(submit).toBeDisabled();
    await userEvent.clear(within(dialog).getByRole('textbox'));
    await userEvent.type(within(dialog).getByRole('textbox'), 'loc-euw1-testb');
    expect(submit).toBeEnabled();
    await userEvent.click(submit);
    expect(attach).toHaveBeenCalledWith(
      { locationId: 'loc-euw1-testb', satelliteId: 'sat-1', networkProfile: 'managed' },
      expect.anything()
    );
  });

  it('suggests loc-<region> for the chosen satellite until the admin types an id', async () => {
    render(<RuntimeLocations />);
    await userEvent.click(screen.getByRole('button', { name: 'AI_MODELS.LOCATIONS.ATTACH' }));
    const dialog = screen.getByTestId('locations-attach');
    await userEvent.selectOptions(within(dialog).getByRole('combobox'), 'sat-1');
    expect(within(dialog).getByRole('textbox')).toHaveValue('loc-eu-west-1');
  });

  it('links to platform regions when no platform satellite is active', async () => {
    state.satellites = [];
    render(<RuntimeLocations />);
    await userEvent.click(screen.getByRole('button', { name: 'AI_MODELS.LOCATIONS.ATTACH' }));
    const empty = screen.getByTestId('locations-no-satellites');
    expect(within(empty).getByRole('link')).toHaveAttribute(
      'href',
      '/platform/regions?owner=platform'
    );
  });
});
