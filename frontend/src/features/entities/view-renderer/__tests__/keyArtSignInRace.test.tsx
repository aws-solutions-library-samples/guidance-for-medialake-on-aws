/**
 * KeyArt and the sign-in race.
 *
 * Right after sign-in the first render requests every `/media/*` image before the
 * media-session cookies exist, and each answers 403. The session heals failed
 * `<img>` elements once the cookies land — but only elements still in the DOM, and
 * KeyArt unmounted its `<img>` on the first error. Measured on a test deployment: every entity
 * card showed initials until a manual reload, while the blurred backdrop behind each
 * (no error handler, so never unmounted) healed.
 *
 * `whenMediaSessionReady` is replaced by a promise each test resolves by hand, so
 * "the cookies have landed" is a line in the test rather than a timing accident.
 */

import { act, fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));

const session = vi.hoisted(() => ({ ready: () => {}, calls: 0 }));
vi.mock('@/shared/api/mediaSession', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api/mediaSession')>();
  const mocked = {
    ...actual,
    whenMediaSessionReady: () => {
      session.calls += 1;
      return new Promise<void>((resolve) => {
        session.ready = resolve;
      });
    },
  };
  return { ...mocked, whenMediaRetryIsWorthIt: () => mocked.whenMediaSessionReady() };
});

import { KeyArt } from '../KeyArt';

const MEDIA_SRC = '/media/display/tenant/default/entity/e-1/poster/abc.jpg';

function subject(src: string | null = MEDIA_SRC) {
  return render(
    <KeyArt
      src={src}
      monogram="MT"
      slug="person"
      title="Mark Twain"
      aspectClass="aspect-[4/5]"
      canChange={false}
    />
  );
}

const state = () => screen.getByTestId('entity-view-key-art').getAttribute('data-key-art-state');
const image = () => screen.getByTestId('entity-view-key-art-image');

beforeEach(() => {
  session.calls = 0;
  session.ready = () => {};
});

describe('a /media/* image that fails before the cookies exist', () => {
  it('shows the monogram while waiting, then retries once the session is ready', async () => {
    subject();
    const first = image();

    fireEvent.error(first);
    // Initials, not a broken image, while the cookies are minted.
    expect(state()).toBe('monogram');
    expect(session.calls).toBe(1);

    await act(async () => session.ready());

    // Back to the photo, as a NEW element: the failed one may already have had its
    // single heal spent by the media session.
    expect(state()).toBe('image');
    expect(image()).not.toBe(first);
    expect(image()).toHaveAttribute('src', MEDIA_SRC);
  });

  it('stays on the monogram when the retry fails too — a missing object is real', async () => {
    subject();
    fireEvent.error(image());
    await act(async () => session.ready());

    fireEvent.error(image());

    expect(state()).toBe('monogram');
    // One retry, never a loop.
    expect(session.calls).toBe(1);
  });

  it('drops the retry when the source changed while waiting', async () => {
    const { rerender } = subject();
    fireEvent.error(image());

    const next = '/media/display/tenant/default/entity/e-1/poster/def.jpg';
    rerender(
      <KeyArt
        src={next}
        monogram="MT"
        slug="person"
        title="Mark Twain"
        aspectClass="aspect-[4/5]"
        canChange={false}
      />
    );
    // A new source starts from a clean slate, whatever the old one was doing.
    expect(state()).toBe('image');
    expect(image()).toHaveAttribute('src', next);

    await act(async () => session.ready());
    expect(image()).toHaveAttribute('src', next);
  });
});

describe('any other image', () => {
  it('falls back at once — no cookie race exists for another origin', () => {
    subject('https://cdn.example/gone.jpg');

    fireEvent.error(image());

    expect(state()).toBe('monogram');
    expect(session.calls).toBe(0);
  });
});
