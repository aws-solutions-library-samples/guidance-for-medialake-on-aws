/** The panel opens on the active chat, else the newest, else a new one. */
import { describe, it, expect } from 'vitest';
import { chooseOpeningSession } from '../openingSession';

describe('chooseOpeningSession', () => {
  const sessions = [
    { id: 'old', updatedAt: 1 },
    { id: 'new', updatedAt: 5 },
  ];
  it('keeps the active chat when it still exists', () => {
    expect(chooseOpeningSession('old', sessions)).toEqual({ kind: 'select', sessionId: 'old' });
  });
  it('opens the most recently updated chat otherwise', () => {
    expect(chooseOpeningSession('gone', sessions)).toEqual({ kind: 'select', sessionId: 'new' });
    expect(chooseOpeningSession(null, sessions)).toEqual({ kind: 'select', sessionId: 'new' });
  });
  it('opens a new chat when there is none', () => {
    expect(chooseOpeningSession(null, [])).toEqual({ kind: 'create' });
  });
});
