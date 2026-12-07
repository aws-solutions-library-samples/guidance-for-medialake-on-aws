/**
 * The draft lifecycle client — read, occ-save, publish, discard.
 *
 * Hand-written `useQuery`/`useMutation` over `api`, matching its siblings in
 * `features/entities/api/index.ts` rather than `createResourceHooks`: a draft is not a
 * plain CRUD resource. It has an optimistic-concurrency envelope and three lifecycle
 * verbs that are not `PATCH`.
 *
 * ## `revision` and `version` are different numbers and must never be swapped
 *
 * `revision` is the OCC token for the DRAFT row: read it, send it back, receive the
 * next one. `version` is the published lifecycle number (`VERSION#{n}`) — what
 * `publish` mints and what `rollback` targets. The server's own models say so
 * (`views_api/models.py`), and a client that confuses them either fails every save or
 * rolls back to a revision number.
 *
 * ## A stale save is a CONFLICT, never a merge
 *
 * `PUT` with a `revision` the server has moved past is `409 ENTITYVIEW-003`, and the
 * server's current revision rides in `error.details`. There is deliberately no merge:
 * two people editing one draft is a situation the platform reports rather than
 * resolves, and silently winning would destroy the other author's work.
 *
 * ## Why the mutations do not invalidate the draft query on success
 *
 * The response already carries the new revision and the definition the server stored,
 * so the cache is written directly. Invalidating instead would refetch the document the
 * author is editing and, in the window before it lands, hand the editor a body older
 * than the one on screen.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, type ApiResponse } from '@/shared/api';
import type { WizardGenerationProvenance } from './wizard';
import type { ViewDefinitionBody, ViewScope } from '@/features/entities/view-renderer';
import { logger } from '@/utils/logger';

/** `GET /entity-views/{entityTypeId}` — the management read model. */
export interface ViewDraftDetail {
  entityTypeId: string;
  scope: ViewScope;
  status: 'draft' | 'active' | 'archived';
  schemaVersion: string;
  /** The OCC token. Send it back on every save. */
  revision: number;
  /** The published lifecycle version, when one exists. */
  version?: number | null;
  /** What publishing this draft would mint. */
  nextVersion?: number | null;
  definition: ViewDefinitionBody;
  createdAt?: string;
  createdBy?: string;
  updatedAt?: string;
  updatedBy?: string;
  /**
   * How this document came to exist: `blank | template | clone | wizard | ai`.
   *
   * Meaningful on a DRAFT; an ACTIVE view carries no lineage by contract and honestly
   * reports `blank`. The editor reads it for one decision — publishing a WIZARD draft over a
   * live view needs the explicit supersede acknowledgment, and without this the
   * editor cannot tell a wizard draft from a hand-authored one.
   */
  generationProvenance?: string;
  /**
   * The AI run's own account, when this draft came from one (stored with the draft, rendered
   * pre-publish).
   *
   * ABSENT on every other provenance. A surface must not render an empty provenance panel beside
   * a wizard draft: it would imply a generation that recorded nothing, which is a different and
   * false claim from "there was no generation".
   */
  generation?: WizardGenerationProvenance | null;
}

/** What `GET /entity-views/{entityTypeId}` returns: a draft, an active view, or both. */
export interface ViewRecord {
  draft?: ViewDraftDetail | null;
  active?: ViewDraftDetail | null;
}

/** `POST /entity-views/{entityTypeId}/publish` and friends. */
export interface ViewLifecycleResult {
  entityTypeId: string;
  scope: ViewScope;
  version: number;
}

export const viewDraftKeys = {
  all: ['entity-views', 'record'] as const,
  detail: (entityTypeId: string) => ['entity-views', 'record', entityTypeId] as const,
};

/**
 * The draft (and the active view) for one entity type.
 *
 * `retry: false` and `staleTime: 0` match `useResolvedView`: an editor must never show
 * a body older than the one it just saved, and a failure here needs to surface rather
 * than be retried behind a spinner.
 */
export function useViewRecord(entityTypeId: string) {
  return useQuery<ViewRecord>({
    queryKey: viewDraftKeys.detail(entityTypeId),
    enabled: entityTypeId !== '',
    queryFn: async () => {
      const response = await api.get<ApiResponse<ViewRecord>>(
        `entity-views/${encodeURIComponent(entityTypeId)}`
      );
      return response.data;
    },
    retry: false,
    staleTime: 0,
  });
}

/** The body of an occ save. */
export interface SaveDraftInput {
  entityTypeId: string;
  /** The revision the editor READ. A mismatch is 409 ENTITYVIEW-003. */
  revision: number;
  definition: ViewDefinitionBody;
}

/**
 * Create the draft (`POST /entity-views`).
 *
 * Separate from {@link useSaveDraft} because the first write of a view has no revision
 * to present: the create path assigns the initial one. An editor opened on a type with
 * no view at all uses this once, then saves.
 */
export function useCreateDraft() {
  const queryClient = useQueryClient();
  return useMutation<ViewDraftDetail, Error, ViewDefinitionBody>({
    mutationFn: async (definition) => {
      const response = await api.post<ApiResponse<ViewDraftDetail>>('entity-views', definition);
      return response.data;
    },
    onSuccess: (draft) => {
      queryClient.setQueryData<ViewRecord>(
        viewDraftKeys.detail(draft.entityTypeId),
        (previous) => ({
          ...(previous ?? {}),
          draft,
        })
      );
    },
    onError: (error) => {
      logger.warn('[ViewBuilder] draft create failed', { message: error.message });
    },
  });
}

/** Save the draft with its occ revision (`PUT /entity-views/{id}/draft`). */
export function useSaveDraft() {
  const queryClient = useQueryClient();
  return useMutation<ViewDraftDetail, Error, SaveDraftInput>({
    mutationFn: async ({ entityTypeId, revision, definition }) => {
      const response = await api.put<ApiResponse<ViewDraftDetail>>(
        `entity-views/${encodeURIComponent(entityTypeId)}/draft`,
        { revision, definition }
      );
      return response.data;
    },
    onSuccess: (draft) => {
      // Written, not invalidated: the response IS the newer document, and a refetch
      // would briefly hand the editor a body older than what is on screen.
      queryClient.setQueryData<ViewRecord>(
        viewDraftKeys.detail(draft.entityTypeId),
        (previous) => ({
          ...(previous ?? {}),
          draft,
        })
      );
    },
    onError: (error) => {
      logger.warn('[ViewBuilder] draft save failed', { message: error.message });
    },
  });
}

/**
 * Publish the draft (`POST /entity-views/{id}/publish`).
 *
 * The publish gate runs server-side and can refuse with `422 ENTITYVIEW-010` carrying
 * every finding — including the publish-only rules a draft is allowed to violate while
 * being composed. So a successful save says nothing about publishability, and the
 * editor must ask this endpoint rather than infer it.
 *
 * On success the resolved-view cache is invalidated: a reader's page changes the moment
 * a publish lands, and the editor's own preview reads through the same key.
 */
export function usePublishDraft() {
  const queryClient = useQueryClient();
  return useMutation<ViewLifecycleResult, Error, string>({
    mutationFn: async (entityTypeId) => {
      const response = await api.post<ApiResponse<ViewLifecycleResult>>(
        `entity-views/${encodeURIComponent(entityTypeId)}/publish`,
        {}
      );
      return response.data;
    },
    onSuccess: (result) => {
      queryClient.invalidateQueries({ queryKey: viewDraftKeys.detail(result.entityTypeId) });
      queryClient.invalidateQueries({ queryKey: ['entity-views', 'resolve', result.entityTypeId] });
    },
    onError: (error) => {
      logger.warn('[ViewBuilder] publish failed', { message: error.message });
    },
  });
}

/**
 * Discard the draft (`DELETE /entity-views/{id}/draft`).
 *
 * Draft-only by contract — there is no route that deletes a published version, and the
 * server's `delete_draft` is the one delete an author's own grant covers.
 */
export function useDiscardDraft() {
  const queryClient = useQueryClient();
  return useMutation<void, Error, string>({
    mutationFn: async (entityTypeId) => {
      await api.delete(`entity-views/${encodeURIComponent(entityTypeId)}/draft`);
    },
    onSuccess: (_result, entityTypeId) => {
      queryClient.invalidateQueries({ queryKey: viewDraftKeys.detail(entityTypeId) });
    },
    onError: (error) => {
      logger.warn('[ViewBuilder] draft discard failed', { message: error.message });
    },
  });
}
