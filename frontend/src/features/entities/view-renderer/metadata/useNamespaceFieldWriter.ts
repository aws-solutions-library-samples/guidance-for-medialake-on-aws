/**
 * `useNamespaceFieldWriter` — ONE implementation of the three write rejections, for
 * every surface that writes a governed namespace field.
 *
 * ## Why it is shared rather than written twice
 *
 * `PATCH /entities/{id}/metadata` can answer a single-field user patch in three
 * ways that are not failures-vs-successes, and a caller that handles two of them
 * reports the third as the wrong thing. A review found exactly that: the
 * metadata card handled all three, the key-art picker handled success and 403, and
 * so a gated key-art write toasted "Key art updated." and closed the panel while
 * the key art had not moved (review). The three shapes are decided HERE, once:
 *
 * - **landed as candidate** — the gate engaged between render and submit. Not an
 *   error, and not a plain success either: the production mirror did NOT move.
 * - **422 `ENTITY_VALIDATION_FAILED`** — a field-level message from
 *   `validationErrors`, which the caller shows beside the value it rejects.
 * - **403 `FORBIDDEN`** — the grant changed between render and submit, so the
 *   capabilities document is invalidated here and the affordance re-resolves. That
 *   invalidation is the half of "the affordance refreshes" a toast alone misses,
 *   which is why it lives in the writer rather than in one caller.
 *
 * What each surface still owns is its WORDING: the card says "Saved." and the
 * picker says "Key art updated.", so the toast strings stay with the caller while
 * the branch algebra does not.
 *
 * Since the key-art write became a namespace-qualified field patch, both
 * surfaces send the identical body shape, which is what makes one writer
 * natural rather than a forced abstraction.
 *
 * `.ts`, not `.tsx`: a hook and its types.
 */

import { useQueryClient } from '@tanstack/react-query';
import { capabilitiesKey } from '@/shared/api/capabilities';
import { logger } from '@/utils/logger';
// Cross-feature import, deliberately: `metadata-edit-model.ts` needs NO change to
// serve entities (it matches on `validationErrors` PRESENCE, not on the error code
// string, so `ENTITY_VALIDATION_FAILED` and `ASSET_VALIDATION_FAILED` both
// resolve). Recorded as a promotion candidate for the next shared-surface pass.
import {
  fieldErrorMessage,
  forbiddenMessage,
  isForbidden,
  landedAsCandidate,
} from '@/features/asset-detail/components/panels/asset-metadata/metadata-edit-model';
import { useUpdateEntityNamespaceField } from '../../api';

/**
 * What one namespace field write resolved to.
 *
 * A discriminated union rather than `{ok, error}`: `candidate` is neither, and the
 * shape that made it optional to notice is the shape that shipped the bug.
 */
export type NamespaceWriteOutcome =
  | { status: 'saved' }
  /** The gate parked the write pending review — the mirror did not move. */
  | { status: 'candidate' }
  /** 422: a field-level validation message. Keep the editor open. */
  | { status: 'invalid'; message: string }
  /** 403: the grant changed. The capabilities document has been invalidated. */
  | { status: 'forbidden'; message: string }
  /** Anything else. Already logged; the caller supplies the wording. */
  | { status: 'failed' };

/** Context for the failure log line — enough to find the write in a trace. */
export interface NamespaceWriteContext {
  entityId: string;
  /** Where the write came from (`section:{id}`, `key-art`). */
  origin: string;
}

export interface NamespaceFieldWriter {
  /** Write one field of one namespace and classify the answer. Never throws. */
  write: (input: {
    namespace: string;
    field: string;
    value: unknown;
    /** Forbidden-branch fallback wording, when the server sends no message. */
    forbiddenFallback: string;
  }) => Promise<NamespaceWriteOutcome>;
  /** Whether a write is in flight, for a caller that disables its control. */
  isPending: boolean;
}

export function useNamespaceFieldWriter(context: NamespaceWriteContext): NamespaceFieldWriter {
  const queryClient = useQueryClient();
  const updateField = useUpdateEntityNamespaceField(context.entityId);

  const write: NamespaceFieldWriter['write'] = async ({
    namespace,
    field,
    value,
    forbiddenFallback,
  }) => {
    try {
      const data = await updateField.mutateAsync({ namespace, field, value });
      // The mutation's own `onSuccess` already invalidated the version chain and
      // the entity mirror, so the candidate chip and banner appear immediately.
      return landedAsCandidate(data.results, namespace)
        ? { status: 'candidate' }
        : { status: 'saved' };
    } catch (error) {
      const inline = fieldErrorMessage(error, namespace, field);
      if (inline) return { status: 'invalid', message: inline };
      if (isForbidden(error)) {
        // The affordance half of the rejection: re-resolve the document so the ✎
        // (and the key-art chip's grant gate) follow the grant that just changed.
        void queryClient.invalidateQueries({ queryKey: capabilitiesKey(true) });
        return { status: 'forbidden', message: forbiddenMessage(error, forbiddenFallback) };
      }
      logger.error('[EntityView] namespace field write failed', {
        entityId: context.entityId,
        origin: context.origin,
        namespace,
        field,
      });
      return { status: 'failed' };
    }
  };

  return { write, isPending: updateField.isPending };
}
