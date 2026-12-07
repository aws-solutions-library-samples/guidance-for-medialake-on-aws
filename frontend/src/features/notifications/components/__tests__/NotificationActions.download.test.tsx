import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }));
vi.mock('../../api/mutations', () => ({
  useRetryNotification: () => ({ mutate: vi.fn(), isPending: false }),
  useDismissNotification: () => ({ mutate: vi.fn() }),
}));

import { NotificationActions } from '../NotificationActions';

describe('NotificationActions for a ready download', () => {
  it('offers Download (download icon) and View in Activity, each following its own link', () => {
    const onNavigate = vi.fn();
    render(
      <NotificationActions
        notification={
          {
            notificationId: 'n1',
            actionUrl: '/?activity=j1',
            actions: [
              { id: 'download', label: 'Download', kind: 'navigate', url: '/?download=j1' },
              {
                id: 'view-download',
                label: 'View in Activity',
                kind: 'navigate',
                url: '/?activity=j1',
              },
            ],
          } as never
        }
        onNavigate={onNavigate}
      />
    );
    const download = screen.getByRole('button', { name: 'Download' });
    expect(download.querySelector('svg.lucide-download')).not.toBeNull();
    fireEvent.click(download);
    expect(onNavigate).toHaveBeenLastCalledWith('/?download=j1');
    fireEvent.click(screen.getByRole('button', { name: 'View in Activity' }));
    expect(onNavigate).toHaveBeenLastCalledWith('/?activity=j1');
  });
});
