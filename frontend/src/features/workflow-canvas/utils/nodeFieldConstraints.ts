/**
 * Cross-field constraints for node configuration — checked while AUTHORING.
 *
 * A node manifest declares each field independently, so a pair of individually
 * valid values can still form a combination the runtime refuses. Those
 * combinations used to surface only when the pipeline executed, as a 4xx from a
 * service the author never called, long after the form was closed.
 *
 * The rules here mirror a specific server-side rejection and cite it, so the two
 * cannot drift silently: if the server relaxes a rule, the citation says where to
 * look. They are deliberately keyed on FIELD SHAPE rather than on a node id, so a
 * future node offering the same pairing inherits the check.
 *
 * Scope: only combinations that are ALWAYS invalid, independent of anything the
 * form cannot see. Anything requiring catalog or manifest data the form does not
 * hold stays with the authoritative server-side validation.
 */

/** A constraint violation, addressed to the field the author should change. */
export interface FieldConstraintViolation {
  /** Field the message is attached to. */
  field: string;
  /** i18n key under the `workflows` namespace. */
  messageKey: string;
}

const asString = (value: unknown): string | undefined =>
  typeof value === 'string' ? value : undefined;

/**
 * Inline (synchronous) embedding is text-only.
 *
 * Server-side rule: backend/src/models/api/routes/embed.ts returns
 * 422 SYNC_TEXT_ONLY for any item whose modality is not `text` on the inline
 * path — "Inline embedding supports text only … Retry with async: true."
 * The only multimodal embedding models on Bedrock have no synchronous entry
 * point at all, so this cannot be satisfied by choosing a different model.
 *
 * Reported against `execution` because that is the field whose default (`async`)
 * is correct: the fix is to leave it alone, not to change the modality the author
 * actually wants.
 */
function syncEmbeddingIsTextOnly(values: Record<string, unknown>): FieldConstraintViolation | null {
  const execution = asString(values.execution);
  const modality = asString(values.modality);
  if (execution !== 'sync') return null;
  if (!modality || modality === 'text') return null;
  return { field: 'execution', messageKey: 'FORM.SYNC_EMBEDDING_TEXT_ONLY' };
}

const RULES = [syncEmbeddingIsTextOnly];

/**
 * Fields the rules above can report against.
 *
 * A caller re-deriving constraint messages needs to know which entries in its
 * error map are OWNED by this module, so a message can be cleared once the
 * pairing is fixed. Declared explicitly rather than probed.
 */
export const CONSTRAINT_FIELDS: ReadonlySet<string> = new Set(['execution']);

/**
 * Every cross-field violation in the current values, keyed by field name.
 *
 * Returns an empty object when the values are consistent, so a caller can spread
 * it into its error map unconditionally.
 */
export function crossFieldConstraintErrors(
  values: Record<string, unknown>
): Record<string, string> {
  const errors: Record<string, string> = {};
  for (const rule of RULES) {
    const violation = rule(values);
    // First violation per field wins, mirroring the form's own error handling.
    if (violation && !errors[violation.field]) {
      errors[violation.field] = violation.messageKey;
    }
  }
  return errors;
}
