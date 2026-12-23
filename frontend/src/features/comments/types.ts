/**
 * Types for the subject-agnostic comments feature (asset-comments spec).
 *
 * A comment is attached to a `subject` — a platform `Ref`: the whole asset, an asset
 * segment of it, or an entity. Threads are addressed by their OWNER (the asset) and
 * each comment carries its own subject and canonical `subjectKey`. Wire shape mirrors
 * the shared backend `Comment` DTO (camelCased at the API boundary).
 */

import type { Ref } from '@/shared/types/ref';

/** The owning aggregate kind a comments surface mounts on. */
export type SubjectType = 'asset' | 'entity';
export type MentionKind = 'user' | 'team';

export interface MentionTarget {
  kind: MentionKind;
  id: string;
}

export interface Comment {
  commentId: string;
  /** The platform ref this comment is on (the whole asset, or a segment of it). */
  subject: Ref;
  /** Canonical key of `subject` — what threads are grouped and filtered by. */
  subjectKey: string;
  tenantId: string;
  author: { id: string };
  /**
   * Friendly author label resolved server-side ("Given Family" → email).
   * Preferred over client-side resolution, which depends on the admin-only
   * `users:list` scope and therefore degraded to raw UUIDs for ordinary roles.
   */
  authorDisplayName?: string;
  /** Label a service author carries (e.g. "Pipeline: Proxy"). Shown instead of any name. */
  authorLabel?: string;
  body: string;
  parentCommentId?: string | null;
  depth: number;
  mentions: MentionTarget[];
  edited: boolean;
  deleted: boolean;
  createdAt: string;
  updatedAt: string;
}

/** A comment plus its (already-nested) replies, for rendering threads. */
export interface CommentThread {
  root: Comment;
  replies: Comment[];
}

/** A mentionable directory candidate (`GET /directory/mentionable`). */
export interface MentionCandidate {
  kind: MentionKind;
  id: string;
  displayName: string;
  secondary?: string;
}

export interface CreateCommentInput {
  body: string;
  parentCommentId?: string | null;
  mentions?: MentionTarget[];
  /** The subject to comment on; omitted = the whole owning asset. */
  subject?: Ref;
}
