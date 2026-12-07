/**
 * Query-key factory for the comments feature.
 *
 * Keyed by `(subjectType, subjectId)` so a realtime frame patches exactly the
 * right cache entry and entity comments (later) never collide with asset ones.
 */

import type { SubjectType } from '../types';

export const commentKeys = {
  all: ['comments'] as const,
  subject: (subjectType: SubjectType, subjectId: string) =>
    [...commentKeys.all, subjectType, subjectId] as const,
  list: (subjectType: SubjectType, subjectId: string) =>
    [...commentKeys.subject(subjectType, subjectId), 'list'] as const,
  mentionable: (query: string) => [...commentKeys.all, 'mentionable', query] as const,
};
