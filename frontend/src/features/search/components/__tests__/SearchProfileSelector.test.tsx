/**
 * When the profile picker is on screen at all, and what it claims is selected.
 *
 * The picker is rendered on every page (TopBar), so these rules are what keeps a
 * single-profile tenant from seeing a control that cannot do anything.
 */
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { SearchProfileSelector } from '../SearchProfileSelector';
import type { SelectableSearchProfile } from '../../types';

const profile = (id: string, name: string, extra: Partial<SelectableSearchProfile> = {}) =>
  ({
    profileId: id,
    name,
    description: '',
    icon: 'search',
    status: 'published',
    isTenantDefault: false,
    degraded: false,
    ...extra,
  }) as SelectableSearchProfile;

describe('SearchProfileSelector — when it appears', () => {
  it('renders nothing while the list has not loaded', () => {
    render(
      <SearchProfileSelector profiles={undefined} selectedProfileId={null} onChange={vi.fn()} />
    );
    expect(screen.queryByTestId('search-profile-trigger')).toBeNull();
  });

  it('renders nothing for a single profile — there is no choice to make', () => {
    render(
      <SearchProfileSelector
        profiles={[profile('system-content-search', 'Search', { isTenantDefault: true })]}
        selectedProfileId={null}
        onChange={vi.fn()}
      />
    );
    expect(screen.queryByTestId('search-profile-trigger')).toBeNull();
  });

  it('renders as soon as there are two', () => {
    render(
      <SearchProfileSelector
        profiles={[profile('a', 'Search', { isTenantDefault: true }), profile('b', 'KB only')]}
        selectedProfileId={null}
        onChange={vi.fn()}
      />
    );
    expect(screen.getByTestId('search-profile-trigger')).toBeInTheDocument();
  });

  it('labels the trigger with the chosen profile, and with the default when following it', () => {
    const two = [profile('a', 'Search', { isTenantDefault: true }), profile('b', 'KB only')];
    const { rerender } = render(
      <SearchProfileSelector profiles={two} selectedProfileId="b" onChange={vi.fn()} />
    );
    expect(screen.getByTestId('search-profile-trigger')).toHaveTextContent('KB only');
    rerender(<SearchProfileSelector profiles={two} selectedProfileId={null} onChange={vi.fn()} />);
    expect(screen.getByTestId('search-profile-trigger')).not.toHaveTextContent('KB only');
  });

  it('falls back to the default label when the remembered profile no longer exists', () => {
    // A profile chosen off the search route is remembered in the persisted store; an
    // administrator can delete it before the next search. The trigger must not show a
    // name that is not in the list, nor crash on the lookup.
    render(
      <SearchProfileSelector
        profiles={[profile('a', 'Search', { isTenantDefault: true }), profile('b', 'KB only')]}
        selectedProfileId="sp-deleted"
        onChange={vi.fn()}
      />
    );
    const trigger = screen.getByTestId('search-profile-trigger');
    expect(trigger).not.toHaveTextContent('sp-deleted');
    expect(trigger).not.toHaveTextContent('KB only');
  });
});
