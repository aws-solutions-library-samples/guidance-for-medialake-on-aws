/**
 * Comment thread-grouping + presentation helpers.
 */

import type { Comment, CommentThread } from './types';

/**
 * Group a flat chronological comment list into threads.
 *
 * Roots (no `parentCommentId`) carry their replies; a reply whose parent is
 * itself a reply is attached to its nearest ROOT ancestor (the backend clamps
 * depth to 3, and the UI renders a flat reply list under each root — deeper
 * nesting reads as a "reply-to @Name" reference, not further indentation).
 * Roots are ordered by most-recent activity (max child createdAt); replies
 * oldest→newest within a thread.
 */
export function groupThreads(comments: Comment[]): CommentThread[] {
  const byId = new Map<string, Comment>();
  for (const c of comments) byId.set(c.commentId, c);

  const rootIdOf = (c: Comment): string => {
    let cur: Comment | undefined = c;
    const guard = new Set<string>();
    while (cur?.parentCommentId && byId.has(cur.parentCommentId) && !guard.has(cur.commentId)) {
      guard.add(cur.commentId);
      cur = byId.get(cur.parentCommentId);
    }
    return cur?.commentId ?? c.commentId;
  };

  const roots: Comment[] = [];
  const repliesByRoot = new Map<string, Comment[]>();
  for (const c of comments) {
    if (!c.parentCommentId) {
      roots.push(c);
      if (!repliesByRoot.has(c.commentId)) repliesByRoot.set(c.commentId, []);
    }
  }
  for (const c of comments) {
    if (!c.parentCommentId) continue;
    const rid = rootIdOf(c);
    if (rid === c.commentId) continue;
    const list = repliesByRoot.get(rid) ?? [];
    list.push(c);
    repliesByRoot.set(rid, list);
  }

  const threads: CommentThread[] = roots.map((root) => {
    const replies = (repliesByRoot.get(root.commentId) ?? []).sort((a, b) =>
      a.createdAt.localeCompare(b.createdAt)
    );
    return { root, replies };
  });

  const lastActivity = (t: CommentThread): string =>
    t.replies.length ? t.replies[t.replies.length - 1].createdAt : t.root.createdAt;

  // Newest activity first (default sort; a UI toggle can reverse this).
  threads.sort((a, b) => lastActivity(b).localeCompare(lastActivity(a)));
  return threads;
}

/** Total comment count including replies (for the section header). */
export function totalCount(comments: Comment[]): number {
  return comments.length;
}

/**
 * Everyone who has participated in the discussion (authored a root OR a reply),
 * with how many comments each wrote, sorted by name.
 *
 * `nameFor` is injected so the caller can prefer the server-resolved
 * `authorDisplayName` and fall back to the client resolver.
 */
export function participantsOf(
  comments: Comment[],
  nameFor: (c: Comment) => string
): Array<{ id: string; name: string; count: number }> {
  const byId = new Map<string, { id: string; name: string; count: number }>();
  for (const c of comments) {
    // A tombstoned comment still proves participation, but its author is no
    // longer meaningful to filter by, so skip it.
    if (c.deleted) continue;
    const id = c.author.id;
    const existing = byId.get(id);
    if (existing) {
      existing.count += 1;
    } else {
      byId.set(id, { id, name: nameFor(c), count: 1 });
    }
  }
  return [...byId.values()].sort((a, b) => a.name.localeCompare(b.name));
}

/**
 * Keep threads that at least one selected participant took part in.
 *
 * Matching is per-THREAD, not per-comment, and a matched thread is returned
 * INTACT: selecting your own name shows the whole conversation you replied in,
 * from the root down, rather than your reply stripped of its context.
 *
 * `deselected` is the set of ids turned off; empty means no filtering at all.
 */
export function filterThreadsByParticipants(
  threads: CommentThread[],
  deselected: Set<string>
): CommentThread[] {
  if (deselected.size === 0) return threads;
  return threads.filter((th) =>
    [th.root, ...th.replies].some((c) => !c.deleted && !deselected.has(c.author.id))
  );
}

/**
 * Deterministic avatar background color for a user id, so a person's avatar
 * color is stable across the thread. Palette uses theme tokens.
 */
const AVATAR_PALETTE = [
  'var(--avatar-1, #6366f1)',
  'var(--avatar-2, #0ea5e9)',
  'var(--avatar-3, #10b981)',
  'var(--avatar-4, #f59e0b)',
  'var(--avatar-5, #ef4444)',
  'var(--avatar-6, #8b5cf6)',
  'var(--avatar-7, #ec4899)',
  'var(--avatar-8, #14b8a6)',
];

export function avatarColor(userId: string): string {
  let hash = 0;
  for (let i = 0; i < userId.length; i += 1) {
    hash = (hash * 31 + userId.charCodeAt(i)) & 0xffffffff;
  }
  return AVATAR_PALETTE[Math.abs(hash) % AVATAR_PALETTE.length];
}
