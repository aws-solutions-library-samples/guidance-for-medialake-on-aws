import { describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import type { ReactNode } from 'react';

const capturedOnSearch = vi.hoisted(() => ({ fn: null as null | ((args: unknown) => void) }));
vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => vi.fn(),
  useLocation: () => ({ pathname: '/assets' }),
  useSearch: () => ({}),
}));
vi.mock('@/shared/components/ui/SearchInput', () => ({
  SearchInput: ({ onSearch }: { onSearch: (args: unknown) => void }) => {
    capturedOnSearch.fn = onSearch;
    return <input aria-label="Search" />;
  },
}));
vi.mock('@/features/search/components/SearchProfileSelector', () => ({
  SearchProfileSelector: () => null,
}));
vi.mock('@/features/search/api', () => ({
  useSearchCapabilities: () => ({ data: undefined }),
  useSelectableSearchProfiles: () => ({ data: [] }),
}));
vi.mock('@/features/search/lens', () => ({
  ScopePill: () => null,
  isSearchScope: () => false,
  previewScope: () => null,
  resolveScope: () => ({ entitiesAvailable: false, scope: 'all' }),
}));
vi.mock('@/features/search/store', () => ({
  useSearchActions: () => ({ setProfileId: vi.fn(), setScope: vi.fn() }),
  useSelectedProfileId: () => null,
  useSelectedScope: () => null,
}));
vi.mock('@/features/search/url-state', () => ({
  nextSearchAddress: () => ({}),
  withTransition: () => ({}),
}));
vi.mock('@/features/search/hooks/useCommittedSearchKey', () => ({
  useCommittedSearchKey: () => '',
}));
vi.mock('@/features/chat/store', () => ({ useUnreadCount: () => 0 }));
let agentGrants = new Set(['read', 'invoke']);
vi.mock('@/authorization', () => ({
  PermissionGate: ({ children }: { children: ReactNode }) => <>{children}</>,
  usePermission: () => ({
    can: (action: string, subject: string) => subject === 'Agent' && agentGrants.has(action),
  }),
}));
vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }));

import { TopBar } from '../TopBar';
import { TopBarSlotOutlet, TopBarSlotProvider } from '@/shared/components/ui/primitives';

// Console has no bar of its own: `TopBar` fills the shell bar's centre slot.
function renderBar() {
  return render(
    <TopBarSlotProvider>
      <TopBarSlotOutlet />
      <TopBar {...props} />
    </TopBarSlotProvider>
  );
}

const props = { onUploadClick: vi.fn(), onChatClick: vi.fn(), onBinClick: vi.fn() };

describe('TopBar on narrow screens', () => {
  // Found on a test deployment: at 390 px the action icons were pushed off-screen by the search bar,
  // so the Bin (Activity) and the bell could not be reached on a phone.
  it('collapses search behind a button below sm, keeping the actions on the row', () => {
    renderBar();
    expect(screen.getByTestId('topbar-search').className).toMatch(/(^|\s)hidden(\s|$)/);
    expect(screen.getByTestId('topbar-search').className).toMatch(/sm:flex/);
    expect(screen.getByTestId('topbar-search-open').className).toMatch(/sm:hidden/);
    expect(screen.getByTestId('topbar-actions').className).not.toMatch(/(^|\s)hidden(\s|$)/);
    expect(screen.getByTestId('topbar-bin')).toBeInTheDocument();
  });

  it('opens search across the row, hiding the actions until it closes', () => {
    renderBar();
    fireEvent.click(screen.getByTestId('topbar-search-open'));
    expect(screen.getByTestId('topbar-search').className).not.toMatch(/(^|\s)hidden(\s|$)/);
    expect(screen.getByTestId('topbar-actions').className).toMatch(/(^|\s)hidden(\s|$)/);
    fireEvent.click(screen.getByTestId('topbar-search-close'));
    expect(screen.getByTestId('topbar-actions').className).not.toMatch(/(^|\s)hidden(\s|$)/);
  });

  it('closes on Escape and after a search runs', () => {
    renderBar();
    fireEvent.click(screen.getByTestId('topbar-search-open'));
    expect(document.activeElement).toBe(screen.getByLabelText('Search'));
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByTestId('topbar-search-close')).toBeNull();
    fireEvent.click(screen.getByTestId('topbar-search-open'));
    act(() =>
      capturedOnSearch.fn?.({ query: 'x', semantic: false, facetValues: {}, origin: 'submit' })
    );
    expect(screen.queryByTestId('topbar-search-close')).toBeNull();
  });
});

describe('TopBar in the shell bar', () => {
  it('renders into the shell centre slot and holds neither the bell nor the tenant switcher', () => {
    const { container } = renderBar();
    const slot = container.querySelector('[data-slot="top-bar-centre"]');
    expect(slot).not.toBeNull();
    expect(slot).toContainElement(screen.getByTestId('topbar'));
    expect(screen.getByTestId('topbar').className).not.toMatch(/fixed/);
    expect(screen.queryByText('Notifications')).toBeNull();
  });
});

describe('TopBar assistant button', () => {
  // A viewer with no agents:* grant was offered the assistant, whose every call is a 403.
  it('shows the assistant to a user who may read and invoke agents', () => {
    agentGrants = new Set(['read', 'invoke']);
    renderBar();
    expect(screen.getByLabelText('TOOLTIPS.AI_ASSISTANT')).toBeInTheDocument();
  });

  it.each([[[]], [['read']], [['invoke']]])(
    'hides it from a user holding only %j on agents',
    (grants: string[]) => {
      agentGrants = new Set(grants);
      renderBar();
      expect(screen.queryByLabelText('TOOLTIPS.AI_ASSISTANT')).toBeNull();
      agentGrants = new Set(['read', 'invoke']);
    }
  );
});
