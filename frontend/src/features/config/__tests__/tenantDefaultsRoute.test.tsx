/**
 * Platform → Tenant Defaults lists only the tenant settings that exist.
 *
 * `semanticSearch` and `workflowCanvas` were removed from the catalog: nothing read
 * them, so their switches changed nothing. `apiKeysEnabled` and the three reference-library
 * defaults (`voiceLibrary`, `characterLibrary`, `styleLibrary`) are what is left.
 * The route is rendered for real — `createFileRoute` is stubbed so `.component` is
 * reachable, as in `features/entities/__tests__/entityDetailRouteFlagGate.test.tsx`.
 */
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockMutate = vi.fn();
const settings = vi.hoisted(() => ({
  data: { tenantDefaults: { apiKeysEnabled: true } } as {
    tenantDefaults?: Record<string, boolean>;
  },
}));

vi.mock('@tanstack/react-router', () => ({
  createFileRoute: () => (options: Record<string, unknown>) => ({ ...options }),
}));
vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('@/features/config', () => ({
  useSystemSettings: () => ({ data: settings.data, isLoading: false, isError: false }),
  useUpdateSystemSettings: () => ({ mutate: mockMutate, isPending: false }),
}));

import { Route } from '@/routes/_layout/platform/tenant-config';

const RouteComponent = (Route as unknown as { component: () => React.ReactElement }).component;

beforeEach(() => {
  mockMutate.mockReset();
  settings.data = { tenantDefaults: { apiKeysEnabled: true } };
});

describe('tenant defaults route', () => {
  it('offers a switch for API keys and one per reference library', () => {
    render(<RouteComponent />);

    const switches = screen.getAllByRole('switch');
    expect(switches).toHaveLength(4);
    expect(screen.getByRole('switch', { name: 'TENANTS.VOICE_LIBRARY' })).not.toBeChecked();
    expect(screen.getByRole('switch', { name: 'TENANTS.CHARACTER_LIBRARY' })).not.toBeChecked();
    expect(screen.getByRole('switch', { name: 'TENANTS.STYLE_LIBRARY' })).not.toBeChecked();
    expect(screen.getByRole('switch', { name: 'TENANTS.API_KEYS' })).toBeChecked();
  });

  it('offers no switch for the removed settings', () => {
    render(<RouteComponent />);

    expect(screen.queryByText('TENANTS.SEMANTIC_SEARCH')).not.toBeInTheDocument();
    expect(screen.queryByText('TENANTS.WORKFLOW_CANVAS')).not.toBeInTheDocument();
  });

  it('ignores removed members a stored record still returns', () => {
    settings.data = {
      tenantDefaults: { apiKeysEnabled: false, semanticSearch: true, workflowCanvas: true },
    };
    render(<RouteComponent />);

    expect(screen.getAllByRole('switch')).toHaveLength(4);
    expect(screen.getByRole('switch', { name: 'TENANTS.API_KEYS' })).not.toBeChecked();
  });

  it('sends only the toggled setting under tenantDefaults', async () => {
    render(<RouteComponent />);

    await userEvent.setup().click(screen.getByRole('switch', { name: 'TENANTS.API_KEYS' }));

    expect(mockMutate).toHaveBeenCalledWith({ tenantDefaults: { apiKeysEnabled: false } });
  });

  it('shows the unavailable notice when the read returned no tenant defaults', () => {
    settings.data = {};
    render(<RouteComponent />);

    expect(screen.queryByRole('switch')).not.toBeInTheDocument();
    expect(screen.getByText('TENANT_CONFIG.SETTINGS_UNAVAILABLE')).toBeInTheDocument();
  });
});
