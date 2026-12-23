/**
 * The profile page changes passwords through the Me API, and keeps the form open
 * when the change fails.
 */

import { describe, it, expect, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ApiError, type ApiErrorResponseBody } from '@/shared/api';
import { changePasswordFailure } from '../hooks/useChangePassword';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));

import { SecurityCard } from '../components/SecurityCard';

function apiError(status: number, code: string): ApiError {
  return new ApiError({ status, error: { code, message: code } } as ApiErrorResponseBody);
}

describe('changePasswordFailure', () => {
  it.each([
    [400, 'INVALID_CURRENT_PASSWORD', 'WRONG_CURRENT_PASSWORD'],
    [400, 'PASSWORD_POLICY_VIOLATION', 'PASSWORD_POLICY'],
    [429, 'TOO_MANY_ATTEMPTS', 'TOO_MANY_ATTEMPTS'],
    // A WAF or API Gateway throttle has no Media Lake error code.
    [429, 'RATE_LIMITED', 'TOO_MANY_ATTEMPTS'],
    [500, 'INTERNAL_ERROR', 'FAILED'],
  ])('maps %s %s to %s', (status, code, failure) => {
    expect(changePasswordFailure(apiError(status, code))).toBe(failure);
  });

  it('treats anything unrecognised as a generic failure', () => {
    expect(changePasswordFailure(new Error('boom'))).toBe('FAILED');
    expect(changePasswordFailure(null)).toBe('FAILED');
  });
});

describe('SecurityCard password form', () => {
  async function submit(result: boolean) {
    const user = userEvent.setup();
    const onChangePassword = vi.fn().mockResolvedValue(result);
    render(
      <SecurityCard
        account={{ status: 'active', mfaEnabled: false }}
        isLoading={false}
        onChangePassword={onChangePassword}
        isChangingPassword={false}
      />
    );
    await user.click(screen.getByRole('button', { name: 'PROFILE.CHANGE_PASSWORD' }));
    const current = screen.getByLabelText('PROFILE.CURRENT_PASSWORD', { selector: 'input' });
    const next = screen.getByLabelText('PROFILE.NEW_PASSWORD', { selector: 'input' });
    await user.type(current, 'old-Passphrase-long');
    await user.type(next, 'new-Passphrase-long');
    await user.type(
      screen.getByLabelText('PROFILE.CONFIRM_NEW_PASSWORD', { selector: 'input' }),
      'new-Passphrase-long'
    );
    const form = screen.getByRole('form', { name: 'PROFILE.CHANGE_PASSWORD' });
    await user.click(within(form).getByRole('button', { name: 'PROFILE.CHANGE_PASSWORD' }));
    expect(onChangePassword).toHaveBeenCalledWith({
      currentPassword: 'old-Passphrase-long',
      newPassword: 'new-Passphrase-long',
    });
    return { current, next };
  }

  it('closes the form when the password changed', async () => {
    await submit(true);
    expect(screen.queryByRole('form', { name: 'PROFILE.CHANGE_PASSWORD' })).toBeNull();
  });

  it('stays open and clears only the current password when it failed', async () => {
    const { current, next } = await submit(false);
    expect(current).toHaveValue('');
    expect(next).toHaveValue('new-Passphrase-long');
  });
});

describe('useChangePassword', () => {
  it('sends a failed change once, even after a 5xx', async () => {
    const { QueryClientProvider } = await import('@tanstack/react-query');
    const { renderHook, act } = await import('@testing-library/react');
    const { createQueryClient } = await import('@/lib/queryClient');
    const { api } = await import('@/shared/api');
    const { useChangePassword } = await import('../hooks/useChangePassword');
    const post = vi.spyOn(api, 'post').mockRejectedValue(apiError(503, 'SERVICE_UNAVAILABLE'));
    const client = createQueryClient();
    const { result } = renderHook(() => useChangePassword(), {
      wrapper: ({ children }) => (
        <QueryClientProvider client={client}>{children}</QueryClientProvider>
      ),
    });
    await act(async () => {
      await result.current
        .mutateAsync({ currentPassword: 'old-Passphrase-long', newPassword: 'new-Passphrase-long' })
        .catch(() => {});
    });
    expect(post).toHaveBeenCalledTimes(1);
    post.mockRestore();
  });
});
