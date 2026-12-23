/**
 * `ActorLabel` — the one place that decides how a recorded actor is rendered.
 *
 * Three surfaces printed a raw Cognito `sub` where a person belongs. The test that
 * matters most here is the last one: the component must NOT reach for the users
 * directory, because that read is gated on `users:list` and an Editor does not have it —
 * so resolving names that way would replace an opaque id with an empty cell on exactly
 * the accounts that read these lists most, and would look correct in any admin account
 * it was tested in.
 */

import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const TRANSLATIONS: Record<string, string> = {
  'common:ACTOR.YOU': 'You',
  'common:ACTOR.SYSTEM': 'System',
  'common:ACTOR.UNKNOWN': 'unknown',
};

const i18nStub = {
  t: (key: string) => TRANSLATIONS[key] ?? key,
  i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
  currentLanguage: 'en',
  changeLanguage: vi.fn(),
  isRTL: false,
  ready: true,
};
vi.mock('@/i18n', () => ({ useI18n: () => i18nStub }));
vi.mock('@/hooks/useI18n', () => ({ useI18n: () => i18nStub }));

const sessionMock = vi.fn();
vi.mock('@/features/auth/store/authStore', () => ({
  useAuthSession: () => sessionMock(),
}));

import { ActorLabel } from '../ActorLabel';

beforeEach(() => {
  sessionMock.mockReturnValue({ user: { id: 'user-me' } });
});

describe('resolving an actor', () => {
  it('says "You" for the signed-in user', () => {
    render(<ActorLabel actorId="user-me" />);
    expect(screen.getByText('You')).toBeInTheDocument();
    expect(screen.queryByText('user-me')).not.toBeInTheDocument();
  });

  it('says "System" when the caller passes the server flag', () => {
    // Preferred over matching the id: a flag is authoritative, an id match is a guess.
    render(<ActorLabel actorId="user-789" isSystem />);
    expect(screen.getByText('System')).toBeInTheDocument();
  });

  it('recognises the platform actor ids without a flag', () => {
    for (const id of ['system-installer', 'system', 'SYSTEM']) {
      const { unmount } = render(<ActorLabel actorId={id} />);
      expect(screen.getByText('System')).toBeInTheDocument();
      unmount();
    }
  });

  it('uses a caller-provided friendly name while keeping the raw id on hover', () => {
    render(<ActorLabel actorId="user-789" resolvedLabel="Alice Example" />);
    const label = screen.getByText('Alice Example');
    expect(label).toHaveAttribute('title', 'user-789');
    expect(label).not.toHaveClass('font-mono');
  });

  it('keeps You and System higher priority than a directory label', () => {
    const { rerender } = render(<ActorLabel actorId="user-me" resolvedLabel="Current Person" />);
    expect(screen.getByText('You')).toBeInTheDocument();

    rerender(<ActorLabel actorId="system-installer" resolvedLabel="system-installer" />);
    expect(screen.getByText('System')).toBeInTheDocument();
  });

  it('shows another person’s id in mono, so it reads as an identifier', () => {
    render(<ActorLabel actorId="user-789" />);
    const label = screen.getByText('user-789');
    expect(label.className).toContain('font-mono');
  });

  it('renders an accessible dash when there is no actor at all', () => {
    render(<ActorLabel actorId={null} />);
    expect(screen.getByText('—')).toHaveAttribute('aria-hidden', 'true');
    expect(screen.getByText('unknown')).toHaveClass('sr-only');
  });

  it('treats an empty string as no actor', () => {
    render(<ActorLabel actorId="" />);
    expect(screen.getByText('—')).toBeInTheDocument();
  });

  it('keeps the caller’s class on the resolved label', () => {
    // The three call sites each have their own type scale; the component supplies the
    // policy, not the styling.
    render(<ActorLabel actorId="user-me" className="text-sm" />);
    expect(screen.getByText('You').className).toContain('text-sm');
  });

  it('does not fall over when nobody is signed in', () => {
    // Rendered during a session refresh, and on any surface reachable before the
    // session settles.
    sessionMock.mockReturnValue({ user: null });
    render(<ActorLabel actorId="user-789" />);
    expect(screen.getByText('user-789')).toBeInTheDocument();
  });
});

describe('an actor who cannot be named', () => {
  it('shows the caller-supplied label and keeps the id as the tooltip', () => {
    render(<ActorLabel actorId="user-789" unresolvedLabel="Another user" />);
    const label = screen.getByText('Another user');
    expect(label).toHaveAttribute('title', 'user-789');
    expect(screen.queryByText('user-789')).not.toBeInTheDocument();
  });

  it('still says "You" for the signed-in user when a fallback label is given', () => {
    render(<ActorLabel actorId="user-me" unresolvedLabel="Another user" />);
    expect(screen.getByText('You')).toBeInTheDocument();
  });

  it('prefers a resolved name over the fallback label', () => {
    render(<ActorLabel actorId="user-789" resolvedLabel="Ada" unresolvedLabel="Another user" />);
    expect(screen.getByText('Ada')).toBeInTheDocument();
  });
});
