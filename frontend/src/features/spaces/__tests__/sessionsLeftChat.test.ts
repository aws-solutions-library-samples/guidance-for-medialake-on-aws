/**
 * A chat the user just left rises: its row takes the time the user left it (the Agents place's
 * time) when that is later than the chat's own time. One chat is still one row.
 */
import { describe, expect, it } from 'vitest';
import { launcherRows, mergeSessions, type ChatLike } from '../sessions';
import { PLACE_MAX_AGE_MS, placeKey } from '../places';

const NOW = Date.UTC(2026, 11, 16, 12);
const MIN = 60_000;
const DAY = 24 * 60 * MIN;

const place = (path: string, at: number, over: Record<string, unknown> = {}) => ({
  path,
  search: '',
  title: 'Agents',
  at,
  ...over,
});
const stored = (spaceId: string, value: unknown) => ({ key: placeKey(spaceId), value });
const chat = (id: string, updatedAt: unknown): ChatLike => ({ id, title: id, updatedAt });
const run = (over: Partial<Parameters<typeof mergeSessions>[0]>) =>
  mergeSessions({
    stored: [],
    chats: [],
    openable: ['agents', 'library', 'console'],
    now: NOW,
    ...over,
  });
const ids = (rows: ReturnType<typeof run>) => rows.map((r) => r.key);

describe('a chat the user left takes the time they left it', () => {
  it('a place newer than the chat gives the chat that time, as one row', () => {
    const rows = run({
      stored: [stored('agents', place('/s/agents/c1', NOW - MIN))],
      chats: [chat('c1', NOW - 30 * DAY)],
    });
    expect(ids(rows)).toEqual(['chat:c1']);
    expect(rows[0].at).toBe(NOW - MIN);
    expect(rows[0].href).toBe('/s/agents/c1');
  });

  it('a chat newer than the place keeps its own time (a message came later)', () => {
    const rows = run({
      stored: [stored('agents', place('/s/agents/c1', NOW - 10 * MIN))],
      chats: [chat('c1', NOW - MIN)],
    });
    expect(rows[0].at).toBe(NOW - MIN);
  });

  it.each([[undefined], [0], [NaN], ['yesterday'], [null], [-5]])(
    'a chat time of %s takes the good place time',
    (bad) => {
      const rows = run({
        stored: [stored('agents', place('/s/agents/c1', NOW - MIN))],
        chats: [chat('c1', bad)],
      });
      expect(rows[0].at).toBe(NOW - MIN);
    }
  );

  it('a place older than 90 days is ignored: the chat keeps its own time', () => {
    const old = NOW - PLACE_MAX_AGE_MS - DAY;
    const rows = run({
      stored: [stored('agents', place('/s/agents/c1', old))],
      chats: [chat('c1', old - 5 * DAY)],
    });
    expect(ids(rows)).toEqual(['chat:c1']);
    expect(rows[0].at).toBe(old - 5 * DAY);
  });

  it('a place in the future counts as now, so it cannot pin the chat to the top', () => {
    const rows = run({
      stored: [stored('agents', place('/s/agents/c1', NOW + 400 * DAY))],
      chats: [chat('c1', NOW - 40 * DAY), chat('c2', NOW - MIN)],
    });
    expect(rows[0].at).toBe(NOW);
    const same = run({
      stored: [stored('agents', place('/s/agents/c1', NOW + 400 * DAY))],
      chats: [chat('c1', NOW - 40 * DAY)],
    });
    expect(same[0].at).toBe(NOW);
  });

  it('the same chat in another spelling of the path matches', () => {
    const rows = run({
      stored: [stored('agents', place('/s/agents/c%2D1/', NOW - MIN))],
      chats: [chat('c-1', NOW - 30 * DAY)],
    });
    expect(ids(rows)).toEqual(['chat:c-1']);
    expect(rows[0].at).toBe(NOW - MIN);
  });

  it('another chat is not touched by the place of this one', () => {
    const rows = run({
      stored: [stored('agents', place('/s/agents/c1', NOW - MIN))],
      chats: [chat('c1', NOW - 30 * DAY), chat('c2', NOW - 20 * DAY)],
    });
    expect(ids(rows)).toEqual(['chat:c1', 'chat:c2']);
    expect(rows[1].at).toBe(NOW - 20 * DAY);
  });

  it('a user who cannot open Agents sees no chat and no Agents place', () => {
    const rows = run({
      openable: ['library'],
      stored: [stored('agents', place('/s/agents/c1', NOW - MIN))],
      chats: [chat('c1', NOW - 30 * DAY)],
    });
    expect(rows).toEqual([]);
  });

  it('an Agents place whose chat is not in the list stays a place row', () => {
    const rows = run({
      stored: [stored('agents', place('/s/agents/gone', NOW - MIN))],
      chats: [chat('c1', NOW - 30 * DAY)],
    });
    expect(ids(rows)).toEqual(['place:agents', 'chat:c1']);
  });

  it('an Agents place that is not a chat address (the Agents root) stays a place row', () => {
    const rows = run({
      stored: [stored('agents', place('/s/agents', NOW - MIN))],
      chats: [chat('c1', NOW - 30 * DAY)],
    });
    expect(ids(rows)).toEqual(['place:agents', 'chat:c1']);
  });
});

describe('the launcher with a chat just left', () => {
  const four = [
    chat('a', NOW - 1 * DAY),
    chat('b', NOW - 2 * DAY),
    chat('c', NOW - 3 * DAY),
    chat('d', NOW - 4 * DAY),
    chat('old', NOW - 30 * DAY),
  ];

  it('rises to the top of the launcher and of the full list', () => {
    const rows = run({
      stored: [stored('agents', place('/s/agents/old', NOW - MIN))],
      chats: four,
    });
    expect(ids(rows)[0]).toBe('chat:old');
    expect(ids(launcherRows(rows))).toEqual(['chat:old', 'chat:a', 'chat:b', 'chat:c']);
  });

  it('keeps the reserved row for the newest place outside Agents', () => {
    const rows = run({
      stored: [
        stored('agents', place('/s/agents/old', NOW - MIN)),
        stored('library', place('/s/library/search', NOW - 10 * DAY)),
      ],
      chats: four,
    });
    expect(ids(launcherRows(rows))).toEqual(['chat:old', 'chat:a', 'chat:b', 'place:library']);
  });
});
