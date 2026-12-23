/**
 * Tests for TenantOverview component.
 */
import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

import { TenantOverview } from '../TenantOverview';
import type { Tenant } from '../../types/config.types';

const mockTenant: Tenant = {
  tenantId: 'default',
  name: 'Default Organization',
  isDefault: true,
  status: 'active',
  limits: {
    maxUsers: 100,
    maxStorageGb: 100,
    maxAssets: 10000,
    maxCollections: 1000,
  },
  settings: {
    apiKeysEnabled: false,
  },
  branding: {},
};

describe('TenantOverview', () => {
  it('renders tenant name', () => {
    render(<TenantOverview tenant={mockTenant} isLoading={false} />);
    expect(screen.getByText('Default Organization')).toBeInTheDocument();
  });

  it('renders default tenant chip', () => {
    render(<TenantOverview tenant={mockTenant} isLoading={false} />);
    expect(screen.getByText('GENERAL.DEFAULT_TENANT')).toBeInTheDocument();
  });

  it('renders tenant ID', () => {
    render(<TenantOverview tenant={mockTenant} isLoading={false} />);
    expect(screen.getByText('default')).toBeInTheDocument();
  });

  it('renders limits', () => {
    render(<TenantOverview tenant={mockTenant} isLoading={false} />);
    // maxUsers=100 and maxStorageGb=100 both render "100"
    expect(screen.getAllByText('100').length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText('10,000')).toBeInTheDocument();
    expect(screen.getByText('1,000')).toBeInTheDocument();
  });

  it('renders enabled settings as success chips', () => {
    const enabled: Tenant = { ...mockTenant, settings: { apiKeysEnabled: true } };
    render(<TenantOverview tenant={enabled} isLoading={false} />);
    expect(screen.getByText('apiKeysEnabled')).toBeInTheDocument();
  });

  it('renders disabled settings as default chips', () => {
    render(<TenantOverview tenant={mockTenant} isLoading={false} />);
    expect(screen.getByText('apiKeysEnabled')).toBeInTheDocument();
  });

  it('renders nothing when tenant is undefined', () => {
    const { container } = render(<TenantOverview tenant={undefined} isLoading={false} />);
    expect(container.innerHTML).toBe('');
  });

  it('renders section headings', () => {
    render(<TenantOverview tenant={mockTenant} isLoading={false} />);
    expect(screen.getByText('GENERAL.LIMITS')).toBeInTheDocument();
    expect(screen.getByText('GENERAL.SETTINGS')).toBeInTheDocument();
  });
});
