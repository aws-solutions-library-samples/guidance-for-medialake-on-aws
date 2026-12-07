/**
 * Tests for the shared InvocationTierNotice.
 *
 * The states matter more than the markup. Each one exists because the alternative is a
 * message that is actively wrong — an empty list rendered as "nothing recorded" when a
 * deeper tier holds matches, or archive rows presented as if they were live.
 */

import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import {
  InvocationTierNotice,
  type InvocationTierMeta,
} from '@/shared/components/observability/InvocationTierNotice';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    // Interpolates, like the real one, so an assertion on the rendered window is
    // meaningful rather than matching a literal placeholder.
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${JSON.stringify(vars)}` : key,
  }),
}));

vi.mock('@/shared/components/ui/primitives', () => ({
  Surface: ({ children, ...rest }: { children?: React.ReactNode }) => (
    <div {...rest}>{children}</div>
  ),
  // Translates React Aria props to DOM props, as the real primitive does.
  Button: ({
    children,
    onPress,
    isDisabled,
    ...rest
  }: {
    children?: React.ReactNode;
    onPress?: () => void;
    isDisabled?: boolean;
  }) => (
    <button onClick={onPress} disabled={isDisabled} {...rest}>
      {children}
    </button>
  ),
}));

const PREFIX = 'AGENTS.INVOCATIONS.TIER';

function renderNotice(meta: InvocationTierMeta, props: Record<string, unknown> = {}) {
  return render(<InvocationTierNotice meta={meta} hasRows={false} keyPrefix={PREFIX} {...props} />);
}

describe('archive provenance', () => {
  it('says rows came from cold storage', () => {
    // The platform rule: a cold read must SAY it came from cold storage. Presenting
    // archive rows identically to live ones hides that a different system answered.
    renderNotice({ searchedTier: 'archive' }, { hasRows: true });
    expect(screen.getByTestId('tier-notice-archive').textContent).toContain(
      `${PREFIX}.FROM_COLD_STORAGE`
    );
  });

  it('distinguishes an empty archive from an empty window', () => {
    renderNotice({ searchedTier: 'archive' }, { hasRows: false });
    expect(screen.getByTestId('tier-notice-archive').textContent).toContain(
      `${PREFIX}.NONE_IN_COLD_STORAGE`
    );
  });
});

describe('a successful live page', () => {
  it('renders nothing', () => {
    // Saying "these are live" on every successful page is noise, and noise is what makes
    // a real notice ignored.
    const { container } = renderNotice({ searchedTier: 'hot' }, { hasRows: true });
    expect(container.firstChild).toBeNull();
  });

  it('renders nothing for the recent tier either', () => {
    const { container } = renderNotice({ searchedTier: 'recent' }, { hasRows: true });
    expect(container.firstChild).toBeNull();
  });
});

describe('escalation order', () => {
  it('offers the cheaper searchable tier before the archive', () => {
    // Escalating straight to the archive would spend an Athena scan to answer a question
    // the middle tier could have.
    const onSearchRecent = vi.fn();
    const onSearchArchive = vi.fn();
    renderNotice(
      { searchedTier: 'hot', recentQueryAvailable: true, coldQueryAvailable: true },
      { onSearchRecent, onSearchArchive }
    );
    expect(screen.getByTestId('tier-notice-offer-recent')).toBeTruthy();
    expect(screen.queryByTestId('tier-notice-offer')).toBeNull();
  });

  it('offers the archive when there is no middle tier', () => {
    renderNotice(
      { searchedTier: 'hot', coldQueryAvailable: true, window: '30d' },
      { onSearchArchive: vi.fn() }
    );
    expect(screen.getByTestId('tier-notice-offer')).toBeTruthy();
  });

  it('offers the archive after the recent tier came back empty', () => {
    // The recent tier has already answered, so the only step left is the archive.
    renderNotice(
      { searchedTier: 'recent', recentQueryAvailable: true, coldQueryAvailable: true },
      { onSearchRecent: vi.fn(), onSearchArchive: vi.fn() }
    );
    expect(screen.getByTestId('tier-notice-offer')).toBeTruthy();
  });

  it('interpolates the window rather than showing a placeholder', () => {
    renderNotice(
      { searchedTier: 'hot', coldQueryAvailable: true, window: '30d' },
      { onSearchArchive: vi.fn() }
    );
    expect(screen.getByTestId('tier-notice-offer').textContent).toContain('30d');
  });
});

describe('the escalation control', () => {
  it('invokes the handler', () => {
    const onSearchArchive = vi.fn();
    renderNotice({ searchedTier: 'hot', coldQueryAvailable: true }, { onSearchArchive });
    screen.getByTestId('search-archive').click();
    expect(onSearchArchive).toHaveBeenCalledOnce();
  });

  it('is disabled while a query runs', () => {
    // So an impatient second click does not start a second scan.
    renderNotice(
      { searchedTier: 'hot', coldQueryAvailable: true },
      { onSearchArchive: vi.fn(), isSearching: true }
    );
    expect(screen.getByTestId('search-archive').hasAttribute('disabled')).toBe(true);
  });

  it('is a button, not automatic', () => {
    // Each step costs more; the archive is billed by bytes scanned. A UI that escalated
    // on its own would scan the whole history every time a page happened to be empty.
    renderNotice({ searchedTier: 'hot', coldQueryAvailable: true }, { onSearchArchive: vi.fn() });
    expect(screen.getByTestId('search-archive').tagName).toBe('BUTTON');
  });
});

describe('when there is genuinely nowhere else to look', () => {
  it('says nothing was recorded', () => {
    renderNotice({ searchedTier: 'hot' });
    expect(screen.getByTestId('tier-notice-empty').textContent).toContain(`${PREFIX}.NONE`);
  });

  it('does not offer a tier without a handler', () => {
    // Availability alone must not render a control that does nothing.
    renderNotice({ searchedTier: 'hot', coldQueryAvailable: true });
    expect(screen.getByTestId('tier-notice-empty')).toBeTruthy();
  });
});

describe('it is surface-agnostic', () => {
  it('uses whichever key prefix it is given', () => {
    // The structure is shared; each surface names its own entity. A copy per surface is
    // how one of them quietly stops saying where the data came from.
    render(
      <InvocationTierNotice
        meta={{ searchedTier: 'archive' }}
        hasRows
        keyPrefix="AI_MODELS.INVOCATIONS.TIER"
      />
    );
    expect(screen.getByTestId('tier-notice-archive').textContent).toContain(
      'AI_MODELS.INVOCATIONS.TIER.FROM_COLD_STORAGE'
    );
  });
});
