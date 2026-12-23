/**
 * NotificationPreferencesCard tests.
 *
 * The card is a per-user setting rendered on /me. These tests assert it reads
 * preferences and that toggling a control issues the right partial PATCH.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, fireEvent } from '@testing-library/react';
import { renderWithProviders } from '@/test/utils';

const mutate = vi.fn();

vi.mock('../../api/queries', () => ({
  useNotificationPreferences: () => ({
    data: {
      userId: 'u-1',
      disabledTypes: [],
      realtimeEnabled: true,
      toastEnabled: true,
      toastDisabledTypes: [],
      emailEnabled: false,
      pushEnabled: false,
    },
    isLoading: false,
  }),
}));

vi.mock('../../api/mutations', () => ({
  useUpdatePreferences: () => ({ mutate, isPending: false }),
}));

import { NotificationPreferencesCard } from '../NotificationPreferencesCard';

describe('NotificationPreferencesCard', () => {
  beforeEach(() => mutate.mockClear());

  it('renders the master switches and per-type rows', () => {
    renderWithProviders(<NotificationPreferencesCard />);
    expect(screen.getByText('Notifications')).toBeInTheDocument();
    expect(screen.getByRole('switch', { name: /Real-time delivery/ })).toBeInTheDocument();
    expect(screen.getByRole('switch', { name: 'Show toast popups' })).toBeInTheDocument();
    expect(screen.getByRole('switch', { name: 'Enable You were mentioned' })).toBeInTheDocument();
  });

  it('disabling the toast master switch PATCHes toastEnabled=false', () => {
    renderWithProviders(<NotificationPreferencesCard />);
    fireEvent.click(screen.getByRole('switch', { name: 'Show toast popups' }));
    expect(mutate).toHaveBeenCalledWith({ toastEnabled: false });
  });

  it('disabling real-time PATCHes realtimeEnabled=false', () => {
    renderWithProviders(<NotificationPreferencesCard />);
    fireEvent.click(screen.getByRole('switch', { name: /Real-time delivery/ }));
    expect(mutate).toHaveBeenCalledWith({ realtimeEnabled: false });
  });

  it('turning a type off PATCHes disabledTypes with that type', () => {
    renderWithProviders(<NotificationPreferencesCard />);
    fireEvent.click(screen.getByRole('switch', { name: 'Enable You were mentioned' }));
    expect(mutate).toHaveBeenCalledWith({ disabledTypes: ['comment_mention'] });
  });

  it('lets a person turn pipeline messages off', () => {
    renderWithProviders(<NotificationPreferencesCard />);
    fireEvent.click(screen.getByRole('switch', { name: 'Enable Messages sent by a pipeline' }));
    expect(mutate).toHaveBeenCalledWith({ disabledTypes: ['pipeline_message'] });
  });

  it('muting a type toast PATCHes toastDisabledTypes with that type', () => {
    renderWithProviders(<NotificationPreferencesCard />);
    // comment_mention toasts by default and is enabled → its toast toggle is on.
    fireEvent.click(screen.getByRole('switch', { name: 'Toast for You were mentioned' }));
    expect(mutate).toHaveBeenCalledWith({ toastDisabledTypes: ['comment_mention'] });
  });

  it('toast is mutable even for types that do not toast by default (WST review #36)', () => {
    renderWithProviders(<NotificationPreferencesCard />);
    // "New comment" (comment_added) does NOT toast by default, but its toast
    // toggle is still available and starts on (enabled + master on), so a user
    // can mute it.
    const toastToggle = screen.getByRole('switch', { name: 'Toast for New comment' });
    expect(toastToggle).not.toBeDisabled();
    fireEvent.click(toastToggle);
    expect(mutate).toHaveBeenCalledWith({ toastDisabledTypes: ['comment_added'] });
  });
});
