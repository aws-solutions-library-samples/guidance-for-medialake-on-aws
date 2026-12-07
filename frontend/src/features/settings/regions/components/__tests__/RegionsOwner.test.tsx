/**
 * The Regions page's owner switch: a platform administrator manages the PLATFORM satellites that
 * AI Models locations attach to, and every region call then carries `owner=platform`.
 */

import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const search = vi.hoisted(() => ({ value: {} as Record<string, string> }));
const can = vi.hoisted(() => vi.fn(() => true));
const owners = vi.hoisted(() => [] as string[]);

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }));
vi.mock('@/utils/logger');
vi.mock('@/authorization', () => ({ usePermission: () => ({ can }) }));
vi.mock('@tanstack/react-router', () => ({
  useSearch: () => search.value,
  useNavigate: () => vi.fn(),
}));
vi.mock('../EnableRegionDialog', () => ({ EnableRegionDialog: () => null }));
vi.mock('../CrossAccountOnboardingDialog', () => ({ CrossAccountOnboardingDialog: () => null }));
vi.mock('../../api', async (orig) => {
  const real = await orig<typeof import('../../api')>();
  return {
    ...real,
    useRegions: () => {
      owners.push(real.useRegionOwner());
      return { data: [], isLoading: false, error: null };
    },
    useSyncRegion: () => ({ mutate: vi.fn() }),
  };
});

const { RegionsListPage } = await import('../RegionsListPage');
const { withOwner } = await import('../../api');

beforeEach(() => {
  search.value = {};
  can.mockReturnValue(true);
  owners.length = 0;
});

describe('RegionsListPage owner', () => {
  it('shows the switch to a platform administrator and acts for the tenant by default', () => {
    render(<RegionsListPage />);
    expect(screen.getByTestId('regions-owner')).toBeInTheDocument();
    expect(screen.getByText('REGIONS.OWNER.TENANT_DESC')).toBeInTheDocument();
    expect(owners[owners.length - 1]).toBe('tenant');
  });

  it('acts for the platform when the URL asks for it', () => {
    search.value = { owner: 'platform' };
    render(<RegionsListPage />);
    expect(screen.getByText('REGIONS.OWNER.PLATFORM_DESC')).toBeInTheDocument();
    expect(screen.getByText('REGIONS.OWNER.PLATFORM_EMPTY_TITLE')).toBeInTheDocument();
    expect(owners[owners.length - 1]).toBe('platform');
  });

  it('never acts for the platform without platform.locations:manage', () => {
    can.mockReturnValue(false);
    search.value = { owner: 'platform' };
    render(<RegionsListPage />);
    expect(screen.queryByTestId('regions-owner')).toBeNull();
    expect(owners[owners.length - 1]).toBe('tenant');
  });
});

describe('withOwner', () => {
  it('adds owner=platform only for the platform', () => {
    expect(withOwner('config/settings/regions', 'tenant')).toBe('config/settings/regions');
    expect(withOwner('config/settings/regions', 'platform')).toBe(
      'config/settings/regions?owner=platform'
    );
    expect(withOwner('config/settings/regions/s?force=true', 'platform')).toBe(
      'config/settings/regions/s?force=true&owner=platform'
    );
  });
});
