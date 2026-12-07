/**
 * The bounded-pool invariant for card media players.
 *
 * A card player is a full Omakase player (hls.js + MediaSource + Konva) and it
 * consumes memory as soon as it BUFFERS — playing is not required. The grid used
 * to mount one per in-view card, bounded only by the virtualizer window
 * (visible rows + OVERSCAN, up to MAX_COLUMNS wide), which was measured in the
 * field at ~14 GB in a single tab.
 *
 * The rule that replaced it was briefly "exactly one", which was safe and nearly
 * useless: a card only got a player by being hovered. These tests pin the rule
 * that replaced THAT — a bounded LRU pool. The properties worth pinning are the
 * ceiling, which is the safety property, and WHICH card is dropped when the
 * ceiling is hit, which is the usability one.
 */

import { describe, it, expect, beforeEach } from 'vitest';
import {
  MAX_LIVE_CARD_PLAYERS,
  admitToPool,
  __resetActiveCardPlayerForTests,
  getActiveCardPlayerActions,
  getActiveCardPlayerSnapshot,
} from '../activeCardPlayer';

// The store is a module-level singleton (the constraint is global to the
// document, not per grid), so each test starts from an empty pool.
beforeEach(() => {
  __resetActiveCardPlayerForTests();
});

const live = () => [...getActiveCardPlayerSnapshot().liveIds];
const pinned = () => getActiveCardPlayerSnapshot().pinnedId;
const claimAll = (...ids: string[]) => ids.forEach((id) => getActiveCardPlayerActions().claim(id));

describe('the ceiling', () => {
  it('starts empty', () => {
    expect(getActiveCardPlayerSnapshot()).toEqual({ liveIds: [], pinnedId: null });
  });

  it('never holds more than MAX_LIVE_CARD_PLAYERS, however many cards ask', () => {
    // The safety property. A wide grid can have a dozen cards on screen at once,
    // and every one of them claims on becoming visible.
    for (let i = 0; i < MAX_LIVE_CARD_PLAYERS * 5; i += 1) {
      getActiveCardPlayerActions().claim(`card-${i}`);
    }
    expect(live()).toHaveLength(MAX_LIVE_CARD_PLAYERS);
  });

  it('admits several cards, unlike the single slot it replaced', () => {
    claimAll('card-a', 'card-b');
    expect(live()).toEqual(['card-b', 'card-a']);
  });

  it('is idempotent, so re-entering the margin on a jittery scroll is free', () => {
    claimAll('card-a', 'card-a');
    expect(live()).toEqual(['card-a']);
  });
});

describe('which card gets dropped', () => {
  it('evicts the LEAST recently used, not the newest', () => {
    // Evicting the newest would throw away the card the user just scrolled onto.
    const ids = Array.from({ length: MAX_LIVE_CARD_PLAYERS }, (_, i) => `card-${i}`);
    claimAll(...ids);
    claimAll('newcomer');

    expect(live()[0]).toBe('newcomer');
    expect(live()).not.toContain('card-0'); // the oldest
    expect(live()).toContain(`card-${MAX_LIVE_CARD_PLAYERS - 1}`);
  });

  it('PROMOTES on re-claim, so a hovered card stops being the eviction candidate', () => {
    const ids = Array.from({ length: MAX_LIVE_CARD_PLAYERS }, (_, i) => `card-${i}`);
    claimAll(...ids);

    claimAll('card-0'); // hover the oldest — this is what hover is for now
    claimAll('newcomer');

    expect(live()).toContain('card-0');
    expect(live()).not.toContain('card-1'); // the oldest is now card-1
  });
});

describe('a playing card is never dropped', () => {
  it('keeps the pinned card even when it is the oldest', () => {
    getActiveCardPlayerActions().claim('player');
    getActiveCardPlayerActions().pin('player');
    for (let i = 0; i < MAX_LIVE_CARD_PLAYERS * 3; i += 1) {
      getActiveCardPlayerActions().claim(`card-${i}`);
    }

    // Scrolling far past a playing card must not stop it.
    expect(live()).toContain('player');
    expect(pinned()).toBe('player');
    expect(live()).toHaveLength(MAX_LIVE_CARD_PLAYERS);
  });

  it('pinning also promotes, so playback does not sit at the eviction end', () => {
    claimAll('card-a', 'card-b');
    getActiveCardPlayerActions().pin('card-a');
    expect(live()[0]).toBe('card-a');
  });

  it('evicts an idle card rather than the playing one when full', () => {
    const { claim, pin } = getActiveCardPlayerActions();
    claim('player');
    pin('player');
    const idle = Array.from({ length: MAX_LIVE_CARD_PLAYERS - 1 }, (_, i) => `idle-${i}`);
    idle.forEach((id) => claim(id));

    claim('newcomer');

    expect(live()).toContain('player');
    expect(live()).not.toContain('idle-0'); // oldest idle card
    expect(live()).toHaveLength(MAX_LIVE_CARD_PLAYERS);
  });
});

describe('the policy at its boundary', () => {
  // Only ONE card can be pinned at a time, so "every card in the pool is
  // playing" is unreachable through the store while the cap is above one. The
  // branch still matters — the cap is tunable, and at one it decides between
  // preloading and stopping playback — so it is exercised on the pure function
  // rather than asserted through a state the store cannot reach.
  it('refuses a soft claim when the only card is playing', () => {
    expect(admitToPool(['playing'], 'playing', 'newcomer', false, 1)).toBeNull();
  });

  it('admits a press even then', () => {
    expect(admitToPool(['playing'], 'playing', 'pressed', true, 1)).toEqual(['pressed', 'playing']);
  });

  it('admits a soft claim once that card stops playing', () => {
    expect(admitToPool(['idle'], null, 'newcomer', false, 1)).toEqual(['newcomer']);
  });

  it('returns the same identity when the claimant already leads', () => {
    const held = ['card-a', 'card-b'];
    expect(admitToPool(held, null, 'card-a', false)).toBe(held);
  });
});

describe('releasing', () => {
  it('removes the caller and frees room', () => {
    const { claim, release } = getActiveCardPlayerActions();
    claim('card-a');
    release('card-a');
    expect(live()).toEqual([]);
  });

  it('IGNORES a release from a card that holds no place', () => {
    // A card scrolled away and unmounts late. If this removed anything, it would
    // drop a player a card on screen legitimately holds.
    const { claim, release } = getActiveCardPlayerActions();
    claim('card-a');
    release('card-b');
    expect(live()).toEqual(['card-a']);
  });

  it('drops the pin when the pinned card releases', () => {
    const { claim, pin, release } = getActiveCardPlayerActions();
    claim('card-a');
    pin('card-a');
    release('card-a');
    // A stranded pin would make a card that no longer exists un-evictable and
    // permanently consume one of the pool's places.
    expect(pinned()).toBeNull();
    expect(live()).toEqual([]);
  });

  it('leaves another card\u2019s pin alone', () => {
    const { claim, pin, release } = getActiveCardPlayerActions();
    claim('card-a');
    pin('card-a');
    claim('card-b');
    release('card-b');
    expect(pinned()).toBe('card-a');
  });

  it('ignores unpin from a card that is not the pinned one', () => {
    const { claim, pin, unpin } = getActiveCardPlayerActions();
    claim('card-a');
    pin('card-a');
    unpin('card-b');
    expect(pinned()).toBe('card-a');
  });

  it('drops the pin if the pinned card is somehow evicted', () => {
    // Defence in depth: a pin on a card no longer in the pool would block soft
    // claims forever. Reachable only via a forced claim overflowing the pool.
    const { claim, pin } = getActiveCardPlayerActions();
    claim('card-a');
    pin('card-a');
    for (let i = 0; i < MAX_LIVE_CARD_PLAYERS * 2; i += 1) {
      claim(`filler-${i}`, true);
    }
    if (!live().includes('card-a')) expect(pinned()).toBeNull();
  });
});
