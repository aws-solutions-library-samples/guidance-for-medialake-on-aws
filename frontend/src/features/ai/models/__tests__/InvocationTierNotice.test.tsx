/**
 * InvocationTierNotice — the component that says where the rows came from.
 *
 * The behaviour under test is honesty about provenance:
 *
 * * an empty recent page must NOT render a flat "nothing found" when the archive
 *   might hold matches, because "never ran" and "ran longer ago than we keep
 *   searchable" are different facts the user can act on differently;
 * * archive rows must be LABELLED as coming from cold storage, since presenting them
 *   identically to live rows hides that a different, slower system answered;
 * * a successful recent page must render nothing, because a notice on every normal
 *   page is noise, and noise is what makes a real notice ignored.
 */

import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { InvocationTierNotice } from '../components/InvocationTierNotice';
import type { InvocationTierMeta } from '../api/invocationHistoryHooks';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    // Returns the key so assertions can target the semantic name rather than
    // English prose, which is free to change without changing meaning. Interpolated
    // values are appended, so a test can still assert the window reached the string
    // — which is the part a manual `.replace` would silently drop.
    t: (key: string, params?: Record<string, unknown>) =>
      params ? `${key} ${Object.values(params).join(' ')}` : key,
  }),
}));

vi.mock('@/shared/components/ui/primitives', () => ({
  Surface: ({ children, ...rest }: Record<string, unknown> & { children?: unknown }) => (
    <div {...rest}>{children as never}</div>
  ),
  // Translates the React Aria props the real Button takes (`onPress`,
  // `isDisabled`) onto their DOM equivalents, which is what RAC itself does — so a
  // test click exercises the same wiring the component relies on.
  Button: ({
    children,
    onPress,
    isDisabled,
    ...rest
  }: Record<string, unknown> & {
    children?: unknown;
    onPress?: () => void;
    isDisabled?: boolean;
  }) => (
    <button {...rest} onClick={onPress} disabled={isDisabled}>
      {children as never}
    </button>
  ),
}));

function meta(overrides: Partial<InvocationTierMeta> = {}): InvocationTierMeta {
  return {
    searchedTier: 'recent',
    window: '30d',
    coldQueryAvailable: false,
    ...overrides,
  };
}

describe('a successful recent page', () => {
  it('renders nothing', () => {
    // Saying "these are live" on every page would be noise.
    const { container } = render(<InvocationTierNotice meta={meta()} hasRows={true} />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe('an empty recent page', () => {
  it('offers long-term storage when the archive might hold matches', () => {
    render(
      <InvocationTierNotice
        meta={meta({ coldQueryAvailable: true })}
        hasRows={false}
        onSearchArchive={() => {}}
      />
    );
    expect(screen.getByTestId('tier-notice-offer')).toBeInTheDocument();
    expect(screen.getByTestId('search-archive')).toBeInTheDocument();
  });

  it('names the window it searched, so "nothing" is qualified', () => {
    render(
      <InvocationTierNotice
        meta={meta({ coldQueryAvailable: true, window: '90d' })}
        hasRows={false}
        onSearchArchive={() => {}}
      />
    );
    // The window is interpolated into the message rather than left generic.
    expect(screen.getByTestId('tier-notice-offer').textContent).toContain('90d');
  });

  it('invokes the archive search when asked', () => {
    const onSearchArchive = vi.fn();
    render(
      <InvocationTierNotice
        meta={meta({ coldQueryAvailable: true })}
        hasRows={false}
        onSearchArchive={onSearchArchive}
      />
    );
    screen.getByTestId('search-archive').click();
    expect(onSearchArchive).toHaveBeenCalledOnce();
  });

  it('shows progress while the archive query runs', () => {
    render(
      <InvocationTierNotice
        meta={meta({ coldQueryAvailable: true })}
        hasRows={false}
        onSearchArchive={() => {}}
        isSearchingArchive={true}
      />
    );
    const button = screen.getByTestId('search-archive');
    expect(button.textContent).toContain('SEARCHING_COLD_STORAGE');
    // Disabled so an impatient second click does not run a second Athena query.
    expect(button).toBeDisabled();
  });

  it('falls back to a plain empty message when there is nowhere else to look', () => {
    // Only NOW is "nothing found" the truth.
    render(<InvocationTierNotice meta={meta()} hasRows={false} />);
    expect(screen.getByTestId('tier-notice-empty')).toBeInTheDocument();
  });

  it('does not offer the archive without a handler for it', () => {
    render(<InvocationTierNotice meta={meta({ coldQueryAvailable: true })} hasRows={false} />);
    expect(screen.queryByTestId('search-archive')).not.toBeInTheDocument();
    expect(screen.getByTestId('tier-notice-empty')).toBeInTheDocument();
  });
});

describe('archive results', () => {
  it('labels rows as coming from long-term storage', () => {
    // Presenting them identically to live rows would hide that a different, slower
    // system answered — which matters when reasoning about freshness.
    render(
      <InvocationTierNotice
        meta={meta({ searchedTier: 'archive', window: 'all' })}
        hasRows={true}
      />
    );
    const notice = screen.getByTestId('tier-notice-archive');
    expect(notice.textContent).toContain('FROM_COLD_STORAGE');
  });

  it('says so distinctly when the archive is empty too', () => {
    // Different message from the recent-empty case: this one means we have now
    // genuinely looked everywhere.
    render(<InvocationTierNotice meta={meta({ searchedTier: 'archive' })} hasRows={false} />);
    expect(screen.getByTestId('tier-notice-archive').textContent).toContain('NONE_IN_COLD_STORAGE');
  });

  it('never offers a further archive search from the archive', () => {
    render(
      <InvocationTierNotice
        meta={meta({ searchedTier: 'archive', coldQueryAvailable: false })}
        hasRows={false}
        onSearchArchive={() => {}}
      />
    );
    expect(screen.queryByTestId('search-archive')).not.toBeInTheDocument();
  });
});
