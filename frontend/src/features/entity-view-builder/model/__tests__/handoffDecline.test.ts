/**
 * The hand-off decline memory — unit tests.
 *
 * What this suite owns is the three claims the module's docstring makes and the toolbar suite
 * can only observe indirectly:
 *
 * * the memory is **per entity type** — declining a page for `person` says nothing about the
 *   next type this author publishes;
 * * it is **session** scoped, not a stored preference — nothing is written to `localStorage`,
 *   because a "not now" that outlives the browser would mean an author who declined once in
 *   March is never offered a page for that type again, on any machine, and the offer is the
 *   only surface that suggests a new type deserves one;
 * * every access **degrades to "not declined"** when storage refuses. Safari private browsing
 *   throws on `sessionStorage`; remembering a dismissal is a nicety and must never be able to
 *   take down the schema toolbar's publish path.
 *
 * The hostile storage is installed as an ACCESSOR spy (`vi.spyOn(window, 'sessionStorage',
 * 'get')`). Spying the method — `vi.spyOn(window.sessionStorage, 'getItem')` — installs
 * cleanly and then does not intercept anything in jsdom, so the refusal rows would have passed
 * against a completely unguarded module. That is not a detail: it is the difference between
 * these three rows meaning something and meaning nothing.
 */

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';

import { declineHandoff, handoffDeclined, resetHandoffDeclines } from '../handoffDecline';

/** A `Storage` that refuses everything, the way Safari private browsing does. */
const refusing = (): Storage => {
  const deny = () => {
    throw new DOMException('The operation is insecure.', 'SecurityError');
  };
  return {
    get length(): number {
      return deny();
    },
    key: deny,
    getItem: deny,
    setItem: deny,
    removeItem: deny,
    clear: deny,
  } as unknown as Storage;
};

describe('the hand-off decline memory', () => {
  beforeEach(() => {
    resetHandoffDeclines();
    window.localStorage.clear();
  });

  afterEach(() => {
    vi.restoreAllMocks();
    resetHandoffDeclines();
  });

  it('remembers a decline for the type it was made for', () => {
    expect(handoffDeclined('person')).toBe(false);

    declineHandoff('person');

    expect(handoffDeclined('person')).toBe(true);
  });

  it('says nothing about a different type', () => {
    declineHandoff('person');

    expect(handoffDeclined('character')).toBe(false);
  });

  it('writes nothing that outlives the session', () => {
    // A decline is a "not now", not a preference. `localStorage` would make it forever.
    declineHandoff('person');

    expect(window.localStorage.length).toBe(0);
    expect(window.sessionStorage.length).toBeGreaterThan(0);
  });

  it('treats an empty type id as nothing to remember', () => {
    // The toolbar reads the slug off a schema that may not have loaded. Writing a decline
    // under `''` would silence the offer for the next type that arrived mid-load.
    declineHandoff('');

    expect(handoffDeclined('')).toBe(false);
    expect(window.sessionStorage.length).toBe(0);
  });

  it('forgets every decline on reset, and nothing else', () => {
    window.sessionStorage.setItem('unrelated', 'keep me');
    declineHandoff('person');
    declineHandoff('character');

    resetHandoffDeclines();

    expect(handoffDeclined('person')).toBe(false);
    expect(handoffDeclined('character')).toBe(false);
    expect(window.sessionStorage.getItem('unrelated')).toBe('keep me');
  });

  describe('when storage refuses (Safari private browsing)', () => {
    beforeEach(() => {
      vi.spyOn(window, 'sessionStorage', 'get').mockReturnValue(refusing());
    });

    it('reads as "not declined" rather than throwing', () => {
      // The offer appears — the same outcome as the very first publish, which is the honest
      // answer when the memory cannot be consulted.
      expect(() => handoffDeclined('person')).not.toThrow();
      expect(handoffDeclined('person')).toBe(false);
    });

    it('swallows a refused write', () => {
      expect(() => declineHandoff('person')).not.toThrow();
    });

    it('swallows a refused reset', () => {
      // `length` and `key()` throw too, so the sweep has to be guarded as a whole and not
      // just per removal.
      expect(() => resetHandoffDeclines()).not.toThrow();
    });
  });
});
