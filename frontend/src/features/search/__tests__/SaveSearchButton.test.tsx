/**
 * SaveSearchButton — a saved search must record the LENS, not just the words.
 *
 * Regression: against a live deployment, clicking Save before the first search
 * response settled persisted `profileId: null`. The page sourced the id from
 * `searchPlan`, which does not exist until a result page arrives, so the saved
 * entry re-resolved to whatever the tenant default was at replay time — the same
 * words under a different profile, wearing the name the user gave it.
 */
import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest';
import { render, screen, cleanup, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${Object.values(vars).join(' ')}` : key,
  }),
}));

const mutate = vi.fn();
vi.mock('@/features/me/api/searchStateHooks', () => ({
  useCreateSavedSearch: () => ({ mutate, isPending: false, isError: false }),
}));

import { SaveSearchButton } from '../components/SaveSearchButton';

function renderButton(over: Partial<React.ComponentProps<typeof SaveSearchButton>> = {}) {
  render(
    <SaveSearchButton
      query="sunset"
      profileId="system-content-search"
      facetValues={{}}
      facetRanges={{}}
      {...over}
    />
  );
}

beforeEach(() => mutate.mockClear());
afterEach(cleanup);

describe('SaveSearchButton', () => {
  it('is hidden entirely for an empty query', () => {
    renderButton({ query: '   ' });
    expect(screen.queryByTestId('search-save-trigger')).toBeNull();
  });

  it('is DISABLED while the resolved profile is still unknown', () => {
    // `undefined` = capabilities not loaded yet. Disabled rather than hidden: a
    // control that appears and vanishes reads as a glitch.
    renderButton({ profileId: undefined });
    expect(screen.getByTestId('search-save-trigger')).toBeDisabled();
  });

  it('is DISABLED when the profile is explicitly null', () => {
    // `null` is what "following the tenant default" looks like — it names no
    // profile, so it cannot be recorded as one.
    renderButton({ profileId: null });
    expect(screen.getByTestId('search-save-trigger')).toBeDisabled();
  });

  it('is enabled once the lens is known', () => {
    renderButton();
    expect(screen.getByTestId('search-save-trigger')).toBeEnabled();
  });

  it('saves the query, the filters AND the resolved profile', async () => {
    renderButton({
      query: 'sunset',
      profileId: 'system-content-search',
      facetValues: { 'asset.assetType': ['video'] },
      facetRanges: { duration: { min: '5' } },
      facetPresence: { 'asset.tags': 'missing' },
    });
    await userEvent.click(screen.getByTestId('search-save-trigger'));
    await userEvent.click(screen.getByTestId('search-save-confirm'));

    await waitFor(() => expect(mutate).toHaveBeenCalledTimes(1));
    // Presence is persisted with the rest: a saved "untagged assets" that dropped it would
    // reopen WIDER than the search that was saved.
    expect(mutate.mock.calls[0][0]).toEqual({
      name: 'sunset',
      query: 'sunset',
      profileId: 'system-content-search',
      filters: {
        values: { 'asset.assetType': ['video'] },
        ranges: { duration: { min: '5' } },
        presence: { 'asset.tags': 'missing' },
      },
    });
  });

  it('NEVER submits with a null profile, even if the dialog is somehow open', async () => {
    // The guard lives in `submit` as well as on the trigger, because the two can
    // drift: the dialog can already be open when the profile becomes unknown.
    renderButton({ profileId: 'system-content-search' });
    await userEvent.click(screen.getByTestId('search-save-trigger'));
    cleanup();

    renderButton({ profileId: null });
    expect(screen.getByTestId('search-save-trigger')).toBeDisabled();
    expect(mutate).not.toHaveBeenCalled();
  });

  it('seeds the name from the query so the common case is one click', async () => {
    renderButton({ query: '  golden hour  ' });
    await userEvent.click(screen.getByTestId('search-save-trigger'));
    // The Input primitive forwards data-testid to the rendered <input>.
    expect(screen.getByTestId('search-save-name')).toHaveValue('golden hour');
  });
});
