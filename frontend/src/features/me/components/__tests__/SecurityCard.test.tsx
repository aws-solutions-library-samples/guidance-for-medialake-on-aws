/**
 * Tests for SecurityCard component.
 */
import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, number>) =>
      opts?.count !== undefined ? `${key}(${opts.count})` : key,
  }),
}));

vi.mock('@/utils/logger', () => ({
  logger: { info: vi.fn(), error: vi.fn(), warn: vi.fn(), debug: vi.fn() },
}));

import { SecurityCard } from '../SecurityCard';

describe('SecurityCard', () => {
  it('shows MFA enabled chip when mfaEnabled is true', () => {
    render(
      <SecurityCard
        account={{ status: 'active', mfaEnabled: true }}
        isLoading={false}
        onChangePassword={vi.fn()}
        isChangingPassword={false}
      />
    );

    expect(screen.getByText('PROFILE.MFA_ENABLED')).toBeInTheDocument();
  });

  it('shows password protected chip when mfaEnabled is false', () => {
    render(
      <SecurityCard
        account={{ status: 'active', mfaEnabled: false }}
        isLoading={false}
        onChangePassword={vi.fn()}
        isChangingPassword={false}
      />
    );

    expect(screen.getByText('PROFILE.PASSWORD_PROTECTED_CHIP')).toBeInTheDocument();
  });

  it('shows change password button', () => {
    render(
      <SecurityCard
        account={{ status: 'active', mfaEnabled: false }}
        isLoading={false}
        onChangePassword={vi.fn()}
        isChangingPassword={false}
      />
    );

    expect(screen.getByRole('button', { name: /PROFILE.CHANGE_PASSWORD/i })).toBeInTheDocument();
  });

  it('shows password form when change password is clicked', async () => {
    const user = userEvent.setup();
    render(
      <SecurityCard
        account={{ status: 'active', mfaEnabled: false }}
        isLoading={false}
        onChangePassword={vi.fn()}
        isChangingPassword={false}
      />
    );

    await user.click(screen.getByRole('button', { name: /PROFILE.CHANGE_PASSWORD/i }));

    // Form should now be visible with password fields
    // RAC TextField renders labels without htmlFor — use text content instead
    expect(screen.getByText(/PROFILE.CURRENT_PASSWORD/i)).toBeInTheDocument();
    expect(screen.getByText(/PROFILE.NEW_PASSWORD/i)).toBeInTheDocument();
  });

  it('has correct aria-label', () => {
    render(
      <SecurityCard
        account={{ status: 'active', mfaEnabled: false }}
        isLoading={false}
        onChangePassword={vi.fn()}
        isChangingPassword={false}
      />
    );

    expect(screen.getByRole('region', { name: /PROFILE.SECURITY_SECTION/i })).toBeInTheDocument();
  });
});
