/**
 * Comments API hooks.
 *
 * Custom hooks (not `createResourceHooks`) because comments are nested under
 * their OWNER: `/{ownerPath}/{ownerId}/comments`. `GET` returns the owner's whole
 * thread — the asset's own comments and every segment's — and each comment names
 * its subject; writes carry the subject (default: the whole owner), and edit/delete
 * name the thread with `?subject=<refKey>`. TanStack Query owns server state; the
 * wire is the platform envelope (`data.items` for lists, `data` for a single
 * comment).
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, type ApiItemsResponse, type ApiResponse } from '@/shared/api';
import { refKey, type Ref } from '@/shared/types/ref';
import type { Comment, CreateCommentInput, MentionCandidate, SubjectType } from '../types';
import { commentKeys } from './commentKeys';

/** Subject type → REST collection segment. */
const SUBJECT_PATH: Record<SubjectType, string> = {
  asset: 'assets',
  entity: 'entities',
};

function commentsPath(subjectType: SubjectType, subjectId: string): string {
  return `${SUBJECT_PATH[subjectType]}/${subjectId}/comments`;
}

/** The owner's whole thread (every subject on it; chronological; grouped by the UI). */
export function useComments(subjectType: SubjectType, subjectId: string | undefined) {
  return useQuery({
    queryKey: commentKeys.list(subjectType, subjectId ?? ''),
    enabled: Boolean(subjectId),
    staleTime: 15 * 1000,
    queryFn: async () => {
      const resp = await api.get<ApiItemsResponse<Comment>>(
        commentsPath(subjectType, subjectId as string)
      );
      return resp.data.items;
    },
  });
}

export function useCreateComment(subjectType: SubjectType, subjectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (input: CreateCommentInput) => {
      const resp = await api.post<ApiResponse<Comment>>(
        commentsPath(subjectType, subjectId),
        input
      );
      return resp.data;
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: commentKeys.list(subjectType, subjectId) });
    },
  });
}

/** The `?subject=` query naming a comment's thread (omitted for the whole owner). */
function threadQuery(subject: Ref | undefined): string {
  if (!subject || subject.kind !== 'asset_segment') return '';
  return `?subject=${encodeURIComponent(refKey(subject))}`;
}

export function useEditComment(subjectType: SubjectType, subjectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async ({ comment, body }: { comment: Comment; body: string }) => {
      const resp = await api.put<ApiResponse<Comment>>(
        `${commentsPath(subjectType, subjectId)}/${comment.commentId}`,
        comment.subject.kind === 'asset_segment' ? { body, subject: comment.subject } : { body }
      );
      return resp.data;
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: commentKeys.list(subjectType, subjectId) });
    },
  });
}

export function useDeleteComment(subjectType: SubjectType, subjectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (comment: Comment) => {
      await api.delete(
        `${commentsPath(subjectType, subjectId)}/${comment.commentId}${threadQuery(comment.subject)}`
      );
      return comment.commentId;
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: commentKeys.list(subjectType, subjectId) });
    },
  });
}

/** Search mentionable principals for the composer (`GET /directory/mentionable`). */
/**
 * Search mentionable principals for the composer (users + teams).
 *
 * Path note: the endpoint lives under `/assets` because the assets Lambda serves
 * it and each API Lambda is exposed as one API Gateway resource pair — a
 * top-level `/directory` path never reached the function and 403'd at the edge.
 */
export function useMentionable(
  query: string,
  enabled: boolean,
  kind: 'user' | 'team' | 'all' = 'all'
) {
  return useQuery({
    queryKey: [...commentKeys.mentionable(query), kind],
    enabled,
    staleTime: 30 * 1000,
    queryFn: async () => {
      const qs = new URLSearchParams({ q: query, kind }).toString();
      const resp = await api.get<ApiItemsResponse<MentionCandidate>>(
        `assets/comments/mentionable?${qs}`
      );
      return resp.data.items;
    },
  });
}
