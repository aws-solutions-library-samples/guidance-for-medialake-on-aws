/**
 * `EditableField` — one metadata row on an entity page, with the gated inline
 * editor.
 *
 * ## Written, not extracted
 *
 * `NamespaceCard`'s `ValueField` is the behavioural reference and is deliberately
 * NOT reused: it is module-private to asset-detail, keyed to the `assets` i18n
 * namespace (asset-worded strings), and styles its micro text with
 * `text-text-tertiary` at `text-[9px]`/`text-[10px]` — which the contrast gate
 * forbids inside `src/features/entities/**`, because `--color-text-tertiary` fails
 * AA below `text-xs` in 16 of 28 theme × mode combos. Micro text here binds
 * `text-ev-micro-muted`.
 *
 * ## The behaviour that is reproduced exactly
 *
 * - read-only text with a ✎ that reveals on **hover AND `:focus-within`** — never
 *   hover-only, which would make the affordance unreachable by keyboard;
 * - click → an input; Enter or blur → commit;
 * - a field-level `Spinner` while the write is in flight;
 * - an inline `role="alert"` message;
 * - **the editor stays OPEN on error**, so the message is next to the value it is
 *   about rather than a toast about a field that has already closed.
 *
 * ## The four read-only states are not all reachable here
 *
 * Exactly one of them is per-FIELD: `system-locked`, from
 * `resolvableTypes[typeToken].keys[field].editable === false`. The other three are
 * whole-namespace or whole-type and live on {@link MetadataCard}. A locked field
 * renders a lock icon AND text — never a bare disabled input, and never colour
 * alone (EXPERIENCE → the four read-only states).
 */

import { useState, type FormEvent } from 'react';
import { clsx } from 'clsx';
import { Lock, Pencil } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Input, Spinner } from '@/shared/components/ui/primitives';
import { formatMetadataValue } from '../../components/entity-metadata-model';

/** What a commit resolves to. `error` non-null keeps the editor open. */
export interface FieldSaveOutcome {
  error: string | null;
}

interface EditableFieldProps {
  /** Namespaces the test ids, so two sections on one page never collide. */
  sectionId: string;
  /** The user's key, rendered VERBATIM — never re-cased (house rule). */
  fieldKey: string;
  value: unknown;
  /**
   * the design system's `.line` key column: 108px in the rail arrangement, 96px in a zone
   * card. Passed in rather than derived here, because only the card knows where it
   * was placed.
   */
  keyColumnClass: string;
  /** Hairline above every row but the first (DESIGN → `.line` rows). */
  withHairline: boolean;
  /** The two-key gate's answer for THIS field. */
  canEdit: boolean;
  /**
   * The type's own schema declares this field non-editable
   * (`keys[field].editable === false`). Rendered as a distinguishable read-only
   * state; only meaningful when `canEdit` is false.
   */
  systemLocked?: boolean;
  /**
   * WHOSE schema locked it — the entity type's, which is the only schema that
   * carries a per-field `editable` flag. Named in the visible text so the state
   * cannot imply the governed namespace's schema said it.
   */
  systemLockedBy?: string;
  onSave: (next: string) => Promise<FieldSaveOutcome>;
}

export function EditableField({
  sectionId,
  fieldKey,
  value,
  keyColumnClass,
  withHairline,
  canEdit,
  systemLocked = false,
  systemLockedBy = '',
  onSave,
}: EditableFieldProps) {
  const { t } = useI18n('entities');
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState('');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const display = formatMetadataValue(value);
  const asDraft = display === '—' ? '' : display;
  const editLabel = t('VIEW_RENDERER.METADATA_EDIT_FIELD', { field: fieldKey });

  /**
   * The rejection rule's other half: **withdraw the editor, not just the pencil.**
   *
   * A 403 on submit means the grant changed between render and submit, the card
   * invalidates the capabilities document, and `canEdit` comes back false. The
   * pencil disappearing is not the affordance refreshing — the pencil only exists
   * in the non-editing branch, so it is already gone the moment the editor opens.
   * The affordance in the caller's hands is the open `<input>`, and leaving it
   * mounted leaves them sitting in a field they no longer hold the grant for,
   * where a blur or Enter fires another write that can only 403 again (confirmed
   * by experiment: a second PATCH did fire).
   *
   * So the editor is DERIVED from both the intent and the permission, not from the
   * intent alone. Derived rather than reset in an effect: an effect that calls
   * `setState` synchronously is a cascading render the lint gate rejects, and the
   * open editor is a function of the current capability — there is no state to keep.
   * The error goes with it, because the message was about a write that is no longer
   * permitted; the card's own grant-less read-only row is what explains the field
   * now.
   */
  const editorOpen = editing && canEdit;

  const beginEdit = () => {
    setDraft(asDraft);
    setError(null);
    setEditing(true);
  };

  const commit = async () => {
    if (saving) return;
    // Belt to the effect's braces: a blur can be dispatched in the same tick the
    // revocation lands, and a commit that has already been un-permitted must not
    // reach the network just because its handler was queued first.
    if (!canEdit) {
      setEditing(false);
      return;
    }
    if (draft === asDraft) {
      setEditing(false);
      return;
    }
    setSaving(true);
    const outcome = await onSave(draft);
    setSaving(false);
    if (outcome.error !== null) {
      // Stays open on purpose — the message belongs beside the value it rejects.
      setError(outcome.error);
      return;
    }
    setError(null);
    setEditing(false);
  };

  const submit = (event: FormEvent) => {
    event.preventDefault();
    void commit();
  };

  return (
    // the design system's `.line` row: a fixed key column beside the value, 4.5px of vertical
    // padding, separated by a hairline. Not stacked — the asset card stacks, but
    // DESIGN gives the entity card a key rail so the values line up down the card.
    <div
      className={clsx(
        'group/field grid min-w-0 items-baseline gap-x-2 py-[4.5px]',
        keyColumnClass,
        withHairline && 'border-t border-[var(--surface-border)]'
      )}
      data-testid={`metadata-field-${sectionId}-${fieldKey}`}
    >
      {/* User keys render verbatim — mono, so a schema id reads as machine text. */}
      <dt className="flex min-w-0 flex-col gap-0.5 font-mono text-micro-1 font-semibold text-ev-micro-muted">
        <span className="truncate" title={fieldKey}>
          {fieldKey}
        </span>
        {!canEdit && systemLocked ? (
          <span
            className="inline-flex shrink-0 items-center gap-0.5 text-ev-micro-muted"
            data-testid={`metadata-field-locked-${sectionId}-${fieldKey}`}
          >
            <Lock aria-hidden="true" className="size-2.5" />
            {/* Icon AND text — colour alone is banned, and a bare lock glyph is
                not a reason. The text names the ENTITY TYPE's schema, which is the
                only one carrying a per-field `editable` flag: the verdict is
                namespace-blind, so an unqualified "the schema" would point the
                reader at the governed namespace, which never said it. */}
            <span>{t('VIEW_RENDERER.METADATA_FIELD_LOCKED', { schema: systemLockedBy })}</span>
          </span>
        ) : null}
      </dt>
      {editorOpen ? (
        <dd>
          <form onSubmit={submit} className="flex flex-col gap-1">
            <span className="flex items-center gap-1">
              <Input
                size="sm"
                aria-label={editLabel}
                value={draft}
                onChange={setDraft}
                onBlur={() => void commit()}
                onKeyDown={(event) => {
                  if (event.key === 'Enter') {
                    event.preventDefault();
                    void commit();
                  }
                }}
                autoFocus
                isInvalid={error !== null}
                className="min-w-0 flex-1"
              />
              {saving ? <Spinner size="sm" aria-hidden="true" /> : null}
            </span>
            {error !== null ? (
              <span
                className="text-micro-1 text-danger"
                role="alert"
                data-testid={`metadata-field-error-${sectionId}-${fieldKey}`}
              >
                {error}
              </span>
            ) : null}
          </form>
        </dd>
      ) : (
        // DESIGN: value 11px/600.
        <dd className="flex min-w-0 items-start gap-1.5 text-[11px] font-semibold text-text">
          {/* Prose wraps, everything else stays one line. A person's description is a
              sentence, and truncating it to a single line hid the part that says who they
              are; a structured value (JSON, ids) keeps the one-line row and its `title`. */}
          <span
            className={clsx(
              'min-w-0',
              typeof value === 'string' ? 'whitespace-pre-line break-words' : 'truncate'
            )}
            title={display}
          >
            {display}
          </span>
          {canEdit ? (
            // Revealed on hover AND focus-within, plus `focus-visible` on the
            // button itself so a keyboard caller never focuses an invisible
            // control. RAC `Button` at `variant="unstyled"`: the anatomy is a 10px
            // glyph that reveals itself, which no primitive variant describes, so
            // the surface stays local while press/aria/focus-ring come from the
            // primitive.
            <Button
              variant="unstyled"
              onPress={beginEdit}
              aria-label={editLabel}
              data-testid={`metadata-field-edit-${sectionId}-${fieldKey}`}
              className={clsx(
                'shrink-0 rounded-sm text-text-secondary opacity-0 transition-opacity',
                'group-hover/field:opacity-100 group-focus-within/field:opacity-100',
                'focus-visible:opacity-100 hover:text-primary'
              )}
            >
              <Pencil aria-hidden="true" className="size-2.5" />
            </Button>
          ) : null}
        </dd>
      )}
    </div>
  );
}
