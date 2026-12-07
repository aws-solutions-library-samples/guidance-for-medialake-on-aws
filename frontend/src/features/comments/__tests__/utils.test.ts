/**
 * Thread-grouping + presentation util tests.
 */
import { describe, it, expect } from 'vitest';
import {
  avatarColor,
  filterThreadsByParticipants,
  groupThreads,
  participantsOf,
  totalCount,
} from '../utils';
import type { Comment } from '../types';

function c(id: string, parent: string | null, createdAt: string): Comment {
  return {
    commentId: id,
    subject: { kind: 'asset', assetId: 'a1' },
    subjectKey: 'ASSET#a1',
    tenantId: 't1',
    author: { id: 'u1' },
    body: 'x',
    parentCommentId: parent,
    depth: parent ? 1 : 0,
    mentions: [],
    edited: false,
    deleted: false,
    createdAt,
    updatedAt: createdAt,
  };
}

describe('groupThreads', () => {
  it('groups replies under their root', () => {
    const threads = groupThreads([
      c('r1', null, '2026-01-01T00:00:00Z'),
      c('c1', 'r1', '2026-01-01T00:01:00Z'),
      c('c2', 'r1', '2026-01-01T00:02:00Z'),
    ]);
    expect(threads).toHaveLength(1);
    expect(threads[0].root.commentId).toBe('r1');
    expect(threads[0].replies.map((r) => r.commentId)).toEqual(['c1', 'c2']);
  });

  it('attaches a reply-to-a-reply to its nearest root ancestor', () => {
    const threads = groupThreads([
      c('r1', null, '2026-01-01T00:00:00Z'),
      c('c1', 'r1', '2026-01-01T00:01:00Z'),
      c('c2', 'c1', '2026-01-01T00:02:00Z'), // reply to a reply → flattened to r1
    ]);
    expect(threads[0].replies.map((r) => r.commentId)).toEqual(['c1', 'c2']);
  });

  it('orders roots by most-recent activity (newest first)', () => {
    const threads = groupThreads([
      c('r1', null, '2026-01-01T00:00:00Z'),
      c('r2', null, '2026-01-01T00:05:00Z'),
      c('c1', 'r1', '2026-01-01T00:10:00Z'), // r1 now has newer activity than r2
    ]);
    expect(threads.map((t) => t.root.commentId)).toEqual(['r1', 'r2']);
  });

  it('orders replies oldest→newest within a thread', () => {
    const threads = groupThreads([
      c('r1', null, '2026-01-01T00:00:00Z'),
      c('c2', 'r1', '2026-01-01T00:05:00Z'),
      c('c1', 'r1', '2026-01-01T00:02:00Z'),
    ]);
    expect(threads[0].replies.map((r) => r.commentId)).toEqual(['c1', 'c2']);
  });
});

describe('totalCount', () => {
  it('counts roots and replies', () => {
    expect(totalCount([c('r1', null, 'a'), c('c1', 'r1', 'b')])).toBe(2);
  });
});

describe('avatarColor', () => {
  it('is deterministic per user id', () => {
    expect(avatarColor('user-1')).toBe(avatarColor('user-1'));
  });
});

describe('participantsOf', () => {
  const withAuthor = (id: string, parent: string | null, author: string) => ({
    ...c(id, parent, '2026-01-01T00:00:00Z'),
    author: { id: author },
  });

  it('includes anyone who wrote a root OR a reply, with counts, sorted by name', () => {
    const out = participantsOf(
      [
        withAuthor('r1', null, 'u-alice'),
        withAuthor('c1', 'r1', 'u-ben'),
        withAuthor('c2', 'r1', 'u-alice'),
      ],
      (cm) => (cm.author.id === 'u-alice' ? 'Alice' : 'Ben')
    );
    expect(out.map((p) => [p.name, p.count])).toEqual([
      ['Alice', 2],
      ['Ben', 1],
    ]);
  });

  it('excludes tombstoned comments from participation', () => {
    const deleted = { ...withAuthor('r1', null, 'u-ghost'), deleted: true };
    const out = participantsOf([deleted, withAuthor('r2', null, 'u-alice')], () => 'X');
    expect(out.map((p) => p.id)).toEqual(['u-alice']);
  });
});

describe('filterThreadsByParticipants', () => {
  const mk = (rootAuthor: string, replyAuthors: string[]) => ({
    root: { ...c('root-' + rootAuthor, null, '2026-01-01T00:00:00Z'), author: { id: rootAuthor } },
    replies: replyAuthors.map((a, i) => ({
      ...c(`r-${rootAuthor}-${i}`, 'root-' + rootAuthor, '2026-01-01T00:0${i}:00Z'),
      author: { id: a },
    })),
  });

  const threadA = mk('u-alice', ['u-ben']); // alice root, ben replied
  const threadB = mk('u-carol', []); // carol only

  it('returns everything when nothing is deselected', () => {
    expect(filterThreadsByParticipants([threadA, threadB], new Set())).toHaveLength(2);
  });

  it('keeps a thread when the selected person only REPLIED, and keeps it WHOLE', () => {
    // Only Ben selected => deselect alice + carol. Ben only replied in threadA.
    const out = filterThreadsByParticipants([threadA, threadB], new Set(['u-alice', 'u-carol']));
    expect(out).toHaveLength(1);
    expect(out[0].root.commentId).toBe('root-u-alice'); // full thread from the start
    expect(out[0].replies).toHaveLength(1);
  });

  it('drops threads the selected people never touched', () => {
    const out = filterThreadsByParticipants([threadA, threadB], new Set(['u-carol']));
    expect(out.map((t) => t.root.commentId)).toEqual(['root-u-alice']);
  });

  it('returns nothing when every participant is deselected', () => {
    const out = filterThreadsByParticipants(
      [threadA, threadB],
      new Set(['u-alice', 'u-ben', 'u-carol'])
    );
    expect(out).toHaveLength(0);
  });
});
