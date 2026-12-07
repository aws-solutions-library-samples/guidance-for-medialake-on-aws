import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { SatelliteRegionsGrid } from '../satellite-columns';
import type { SatelliteRecord } from '../../types';

function makeSatellite(overrides: Partial<SatelliteRecord> = {}): SatelliteRecord {
  return {
    id: 'sat-1',
    satelliteId: 'sat-1',
    tenantId: 'tenant-1',
    region: 'us-west-2',
    accountId: '111111111111',
    displayName: 'US West Prod',
    type: 'same-account',
    status: 'active',
    managedBy: 'app',
    layerSyncStatus: 'current',
    artifactSyncStatus: 'current',
    activeConnectors: 3,
    activePipelines: 2,
    createdBy: 'someone',
    createdAt: '2026-01-01T00:00:00Z',
    updatedAt: '2026-01-01T00:00:00Z',
    ...overrides,
  };
}

describe('SatelliteRegionsGrid', () => {
  it('renders satellite rows in a grid', () => {
    render(
      <SatelliteRegionsGrid
        satellites={[makeSatellite()]}
        onSync={vi.fn()}
        onUpdate={vi.fn()}
        onDecommission={vi.fn()}
      />
    );
    expect(screen.getByRole('grid')).toBeInTheDocument();
    expect(screen.getByText('us-west-2')).toBeInTheDocument();
    expect(screen.getByText('US West Prod')).toBeInTheDocument();
  });

  it('fires the sync row action', async () => {
    const onSync = vi.fn();
    const sat = makeSatellite();
    render(
      <SatelliteRegionsGrid
        satellites={[sat]}
        onSync={onSync}
        onUpdate={vi.fn()}
        onDecommission={vi.fn()}
      />
    );
    await userEvent.click(screen.getByRole('button', { name: 'Row actions' }));
    await userEvent.click(screen.getByRole('menuitem', { name: 'Sync' }));
    expect(onSync).toHaveBeenCalledWith(sat);
  });

  it('fires the decommission row action', async () => {
    const onDecommission = vi.fn();
    const sat = makeSatellite();
    render(
      <SatelliteRegionsGrid
        satellites={[sat]}
        onSync={vi.fn()}
        onUpdate={vi.fn()}
        onDecommission={onDecommission}
      />
    );
    await userEvent.click(screen.getByRole('button', { name: 'Row actions' }));
    await userEvent.click(screen.getByRole('menuitem', { name: 'Decommission' }));
    expect(onDecommission).toHaveBeenCalledWith(sat);
  });

  it('hides the Update action for same-account satellites', async () => {
    render(
      <SatelliteRegionsGrid
        satellites={[makeSatellite({ type: 'same-account' })]}
        onSync={vi.fn()}
        onUpdate={vi.fn()}
        onDecommission={vi.fn()}
      />
    );
    await userEvent.click(screen.getByRole('button', { name: 'Row actions' }));
    expect(screen.queryByRole('menuitem', { name: 'Update Regions' })).toBeNull();
  });

  it('shows the Update action for cross-account satellites', async () => {
    render(
      <SatelliteRegionsGrid
        satellites={[makeSatellite({ type: 'cross-account-cross-region' })]}
        onSync={vi.fn()}
        onUpdate={vi.fn()}
        onDecommission={vi.fn()}
      />
    );
    await userEvent.click(screen.getByRole('button', { name: 'Row actions' }));
    expect(screen.getByRole('menuitem', { name: 'Update Regions' })).toBeInTheDocument();
  });
});
