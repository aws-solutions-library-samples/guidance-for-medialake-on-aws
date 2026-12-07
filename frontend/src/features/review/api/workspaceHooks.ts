/**
 * Workspace server-state hooks (annotations, comments, decisions, lifecycle).
 *
 * TanStack Query owns ALL server state. Annotations use gesture-commit
 * POST + debounced PUT with optimistic reconcile; a failed write keeps
 * the annotation locally with a retry affordance (surfaced by the mutation's
 * error state — no drafts store). Decisions always send a fresh Idempotency-Key
 * header; a 409 (`REVIEW_ALREADY_DECIDED`) is surfaced to the caller to
 * refresh + toast.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, ApiError, type ApiItemsResponse, type ApiResponse } from '@/shared/api';
import type {
  Annotation,
  Comment,
  CreateAnnotationInput,
  CreateCommentInput,
  DecisionInput,
  DecisionResult,
  UpdateAnnotationInput,
} from '../types/review';
import { reviewCustomKeys, reviewKeys } from './reviewKeys';

// Annotations — GET/POST/PUT/DELETE reviews/{id}/annotations[/{annId}]

/** All annotations for a review, optionally scoped to one revision cycle. */
export function useAnnotations(
  reviewId: string | undefined,
  revisionCycle?: number,
  options: { enabled?: boolean } = {}
) {
  return useQuery<Annotation[], Error>({
    queryKey: reviewCustomKeys.annotations(reviewId ?? '', revisionCycle),
    queryFn: async () => {
      const qs =
        revisionCycle !== undefined ? `?revisionCycle=${encodeURIComponent(revisionCycle)}` : '';
      const response = await api.get<ApiItemsResponse<Annotation>>(
        `reviews/${reviewId}/annotations${qs}`
      );
      return response.data.items;
    },
    enabled: Boolean(reviewId) && (options.enabled ?? true),
    staleTime: 15 * 1000,
  });
}

/** Gesture-commit create. Invalidates the annotation list on success. */
export function useCreateAnnotation(reviewId: string) {
  const qc = useQueryClient();
  return useMutation<Annotation, ApiError, CreateAnnotationInput>({
    // Fail rather than pause while offline. TanStack's default `online` mode parks the
    // mutation silently until reconnect, and a reload in the meantime dropped the note with
    // no message; failing surfaces the caller's "couldn't create" toast instead.
    networkMode: 'always',
    mutationFn: async (input) => {
      const response = await api.post<ApiResponse<Annotation>>(
        `reviews/${reviewId}/annotations`,
        input
      );
      return response.data;
    },
    onSuccess: (created) => {
      // Put the new annotation in the cached lists now, so its marker and the inline note
      // editor render without waiting for the refetch. Annotation lists are the 5-part
      // keys under the review detail; longer keys under the same prefix are comment threads.
      qc.setQueriesData<Annotation[]>(
        {
          queryKey: [...reviewKeys.detail(reviewId), 'annotations'],
          predicate: (q) => q.queryKey.length === 5,
        },
        (list) =>
          Array.isArray(list) && !list.some((a) => a.annotationId === created.annotationId)
            ? [...list, created]
            : list
      );
      void qc.invalidateQueries({ queryKey: reviewKeys.detail(reviewId) });
    },
  });
}

/**
 * Debounced body edit / status toggle. Optimistically patches the
 * cached annotation and reconciles on success; on failure the previous value is
 * restored and the mutation surfaces `isError` so the UI can offer a retry.
 */
export function useUpdateAnnotation(reviewId: string, revisionCycle?: number) {
  const qc = useQueryClient();
  const key = reviewCustomKeys.annotations(reviewId, revisionCycle);
  return useMutation<
    Annotation,
    ApiError,
    { annotationId: string; data: UpdateAnnotationInput },
    { previous?: Annotation[] }
  >({
    // See useCreateAnnotation: fail visibly offline instead of pausing silently.
    networkMode: 'always',
    mutationFn: async ({ annotationId, data }) => {
      const response = await api.put<ApiResponse<Annotation>>(
        `reviews/${reviewId}/annotations/${annotationId}`,
        data
      );
      return response.data;
    },
    onMutate: async ({ annotationId, data }) => {
      await qc.cancelQueries({ queryKey: key });
      const previous = qc.getQueryData<Annotation[]>(key);
      if (previous) {
        qc.setQueryData<Annotation[]>(
          key,
          previous.map((a) =>
            a.annotationId === annotationId
              ? { ...a, ...data, updatedAt: new Date().toISOString() }
              : a
          )
        );
      }
      return { previous };
    },
    onError: (_err, _vars, context) => {
      if (context?.previous) qc.setQueryData(key, context.previous);
    },
    onSuccess: (updated) => {
      qc.setQueryData<Annotation[]>(key, (list) =>
        (list ?? []).map((a) => (a.annotationId === updated.annotationId ? updated : a))
      );
    },
  });
}

/** Delete an annotation (author-only server-side). */
export function useDeleteAnnotation(reviewId: string, revisionCycle?: number) {
  const qc = useQueryClient();
  const key = reviewCustomKeys.annotations(reviewId, revisionCycle);
  return useMutation<void, ApiError, string, { previous?: Annotation[] }>({
    mutationFn: async (annotationId) => {
      await api.delete(`reviews/${reviewId}/annotations/${annotationId}`);
    },
    onMutate: async (annotationId) => {
      await qc.cancelQueries({ queryKey: key });
      const previous = qc.getQueryData<Annotation[]>(key);
      if (previous) {
        qc.setQueryData<Annotation[]>(
          key,
          previous.filter((a) => a.annotationId !== annotationId)
        );
      }
      return { previous };
    },
    onError: (_err, _id, context) => {
      if (context?.previous) qc.setQueryData(key, context.previous);
    },
  });
}

// Comments — GET/POST/PUT/DELETE .../annotations/{annId}/comments

/** Comment thread on an annotation (depth ≤ 3 rendering). */
export function useComments(
  reviewId: string,
  annotationId: string | undefined,
  options: { enabled?: boolean } = {}
) {
  return useQuery<Comment[], Error>({
    queryKey: reviewCustomKeys.comments(reviewId, annotationId ?? ''),
    queryFn: async () => {
      const response = await api.get<ApiItemsResponse<Comment>>(
        `reviews/${reviewId}/annotations/${annotationId}/comments`
      );
      return response.data.items;
    },
    enabled: Boolean(annotationId) && (options.enabled ?? true),
    staleTime: 15 * 1000,
  });
}

/** Post a comment / reply (mentions grant review-scoped access). */
export function useCreateComment(reviewId: string, annotationId: string) {
  const qc = useQueryClient();
  return useMutation<Comment, ApiError, CreateCommentInput>({
    mutationFn: async (input) => {
      const response = await api.post<ApiResponse<Comment>>(
        `reviews/${reviewId}/annotations/${annotationId}/comments`,
        input
      );
      return response.data;
    },
    onSuccess: () => {
      void qc.invalidateQueries({
        queryKey: reviewCustomKeys.comments(reviewId, annotationId),
      });
    },
  });
}

/** Edit a comment body (author-only). */
export function useUpdateComment(reviewId: string, annotationId: string) {
  const qc = useQueryClient();
  return useMutation<Comment, ApiError, { commentId: string; body: string }>({
    mutationFn: async ({ commentId, body }) => {
      const response = await api.put<ApiResponse<Comment>>(
        `reviews/${reviewId}/annotations/${annotationId}/comments/${commentId}`,
        { body }
      );
      return response.data;
    },
    onSuccess: () => {
      void qc.invalidateQueries({
        queryKey: reviewCustomKeys.comments(reviewId, annotationId),
      });
    },
  });
}

/** Delete a comment (author-only). */
export function useDeleteComment(reviewId: string, annotationId: string) {
  const qc = useQueryClient();
  return useMutation<void, ApiError, string>({
    mutationFn: async (commentId) => {
      await api.delete(`reviews/${reviewId}/annotations/${annotationId}/comments/${commentId}`);
    },
    onSuccess: () => {
      void qc.invalidateQueries({
        queryKey: reviewCustomKeys.comments(reviewId, annotationId),
      });
    },
  });
}

// Decisions — POST reviews/{id}/decision (F7, Idempotency-Key REQUIRED)

/** Generate a fresh idempotency key for one decision attempt. */
export function newIdempotencyKey(): string {
  return crypto.randomUUID();
}

/**
 * Submit a decision (whole-review or per-segment). Every call MUST carry a
 * fresh `Idempotency-Key`; callers pass one via `idempotencyKey` so a retry of
 * the *same* logical decision reuses it while a *new* decision gets a new key.
 * A 409 surfaces as `ApiError` (code CONFLICT) for the caller to refresh + toast.
 */
export function useSubmitDecision(reviewId: string) {
  const qc = useQueryClient();
  return useMutation<DecisionResult, ApiError, { input: DecisionInput; idempotencyKey: string }>({
    mutationFn: async ({ input, idempotencyKey }) => {
      const response = await api.post<ApiResponse<DecisionResult> | DecisionResult>(
        `reviews/${reviewId}/decision`,
        input,
        { headers: { 'Idempotency-Key': idempotencyKey } }
      );
      // The decision route responds with `convert_case=false` and no envelope
      // wrapper for the payload it builds; tolerate both shapes.
      return 'data' in (response as ApiResponse<DecisionResult>)
        ? (response as ApiResponse<DecisionResult>).data
        : (response as DecisionResult);
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: reviewKeys.detail(reviewId) });
    },
  });
}

// Lifecycle actions — skip / reassign / resubmit

/** Skip the review (required reason). */
export function useSkipReview(reviewId: string) {
  const qc = useQueryClient();
  return useMutation<void, ApiError, { reason: string }>({
    mutationFn: async ({ reason }) => {
      await api.post(`reviews/${reviewId}/skip`, { reason });
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: reviewKeys.all });
    },
  });
}

/**
 * Replace the review's assignees in one version-guarded step (fixes
 * F-H1). `[]` returns it unassigned to its queue; a stale `expectedVersion` is a 409.
 */
export function useReassignReview(reviewId: string) {
  const qc = useQueryClient();
  return useMutation<void, ApiError, { assignees: string[]; expectedVersion?: number }>({
    mutationFn: async (input) => {
      await api.post(`reviews/${reviewId}/reassign`, input);
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: reviewKeys.all });
    },
  });
}

/** Resubmit after changes were requested (requester/owner). */
export function useResubmitReview(reviewId: string) {
  const qc = useQueryClient();
  return useMutation<void, ApiError, { notes?: string }>({
    mutationFn: async ({ notes }) => {
      await api.post(`reviews/${reviewId}/resubmit`, notes ? { notes } : {});
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: reviewKeys.all });
    },
  });
}

/**
 * Persist checklist ticks with the review record — debounced by the
 * caller. `PUT reviews/{id}/checklist` replaces the full tick state.
 */
export function useUpdateChecklist(reviewId: string) {
  const qc = useQueryClient();
  return useMutation<void, ApiError, { checklist: Array<{ itemId: string; checked: boolean }> }>({
    mutationFn: async (input) => {
      await api.put(`reviews/${reviewId}/checklist`, input);
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: reviewKeys.detail(reviewId) });
    },
  });
}
