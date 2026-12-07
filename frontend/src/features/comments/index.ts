/**
 * Comments feature — subject-agnostic ad-hoc discussion threads.
 *
 * Mount `CommentsSection` with a `{subjectType, subjectId}` on any subject's
 * detail surface (asset now, entity later).
 */

export { CommentsSection } from './components/CommentsSection';
export type { CommentsSectionProps } from './components/CommentsSection';
export { CommentsPanel } from './components/CommentsPanel';
export type { CommentsPanelProps } from './components/CommentsPanel';
export type { Comment, MentionTarget, SubjectType } from './types';
