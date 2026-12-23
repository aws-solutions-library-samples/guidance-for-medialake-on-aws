/**
 * The tenant modals pick users from EVERY tenant, searched by email.
 *
 * They used `GET /users`, which lists the platform admin's own current tenant
 * (first page only), so nobody from another tenant could be chosen as a new
 * tenant's first admin or added as a member.
 */
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockUseGlobalUsers = vi.fn();

vi.mock('@/features/users/api', () => ({
  useGlobalUsers: (params: unknown) => mockUseGlobalUsers(params),
}));

// Pass the value straight through so a typed query reaches the hook at once.
vi.mock('@/hooks/useDebouncedValue', () => ({ useDebouncedValue: <T,>(v: T) => v }));

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('@/utils/logger', () => ({ logger: { info: vi.fn(), error: vi.fn(), warn: vi.fn() } }));

const { TenantCreateModal } = await import('../TenantCreateModal');

describe('TenantCreateModal first-admin picker', () => {
  beforeEach(() => {
    mockUseGlobalUsers.mockReset();
    mockUseGlobalUsers.mockReturnValue({ data: { data: { items: [] } } });
  });

  it('searches the global user list by email prefix', async () => {
    render(
      <TenantCreateModal isOpen={true} onClose={vi.fn()} onSubmit={vi.fn()} isPending={false} />
    );

    expect(mockUseGlobalUsers).toHaveBeenLastCalledWith(
      expect.objectContaining({ enabled: true, q: '' })
    );

    await userEvent
      .setup()
      .type(screen.getByRole('textbox', { name: 'TENANTS.SEARCH_USERS_BY_EMAIL' }), 'ada@');

    expect(mockUseGlobalUsers).toHaveBeenLastCalledWith(expect.objectContaining({ q: 'ada@' }));
  });

  it('does not query users while the dialog is closed', () => {
    render(
      <TenantCreateModal isOpen={false} onClose={vi.fn()} onSubmit={vi.fn()} isPending={false} />
    );
    expect(mockUseGlobalUsers).toHaveBeenLastCalledWith(
      expect.objectContaining({ enabled: false })
    );
  });
});

describe('TenantCreateModal features', () => {
  beforeEach(() => {
    mockUseGlobalUsers.mockReset();
    mockUseGlobalUsers.mockReturnValue({ data: { data: { items: [] } } });
  });

  it('offers API keys and none of the removed features', () => {
    render(
      <TenantCreateModal isOpen={true} onClose={vi.fn()} onSubmit={vi.fn()} isPending={false} />
    );

    expect(screen.getByRole('switch', { name: 'TENANTS.API_KEYS' })).toBeInTheDocument();
    expect(screen.queryByRole('switch', { name: 'TENANTS.SEMANTIC_SEARCH' })).toBeNull();
    expect(screen.queryByRole('switch', { name: 'TENANTS.WORKFLOW_CANVAS' })).toBeNull();
  });
});
