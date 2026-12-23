/**
 * The inspector's shared control vocabulary.
 *
 * One home for the shapes every inspector group needs — a labelled group, a provenance
 * tag, a clearable select, a picker over field options, and a removable list of them — so
 * the bindings, style, editing and action forms read as variations of one grammar instead
 * of five hand-rolled layouts.
 *
 * ## Why {@link SelectField} exists, and why it is the only Select in this feature
 *
 * A RAC `Select` **cannot be returned to no selection**. `useSelectState` runs with
 * `disallowEmptySelection`, so the listbox never delivers `null`, and the wrapper's own
 * handler filters `null` on top of that. There is no clear item and no clear gesture.
 *
 * That is fine for a control over a closed, required choice — a zone is `a` or `b` — and
 * wrong for every OPTIONAL key in this contract, which is most of them. A renderer, a
 * density, an aspect, a namespace, an asset type, a direction, a default depth: absent is a
 * meaningful, DIFFERENT document from any offered value, because absent is what makes the
 * registry default answer. An author who binds one and changes their mind had no way back.
 *
 * So the clear affordance is a real, separate control beside the select — rendered only
 * when there is something to clear — rather than an option inside it. The primitive gap is
 * filed; this does not paper over it, it just refuses to ship ten one-way doors while it is
 * open.
 *
 * `selectedKey` is passed as `?? null`, never `?? undefined`: in react-stately `undefined`
 * means UNCONTROLLED, so a select whose value is cleared in the document would keep
 * displaying the stale selection it happened to have.
 */

import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { Button, Select, SelectItem } from '@/shared/components/ui/primitives';
import type { FieldOption } from '../../model/fieldCatalog';
import type { Provenance } from '../../model/provenance';

/** A titled group of controls. */
export function Group({
  title,
  children,
  testId,
}: {
  title: string;
  children: React.ReactNode;
  testId?: string;
}) {
  return (
    <section className="space-y-2" data-testid={testId}>
      <h3 className="text-micro-2 font-extrabold uppercase text-ev-micro-muted">{title}</h3>
      {children}
    </section>
  );
}

/**
 * A test-addressable wrapper for one control.
 *
 * The `Select` primitive declares a CLOSED prop interface with no rest spread, so a
 * `data-testid` passed to it is silently dropped — the same family of gap as `Button` not
 * forwarding `role`. Wrapping is the honest workaround: the handle lands on an element that
 * really carries it, and nothing pretends the primitive forwards what it does not.
 */
export function Field({ testId, children }: { testId: string; children: React.ReactNode }) {
  return (
    <div className="space-y-1" data-testid={testId}>
      {children}
    </div>
  );
}

/** A short muted note under a control. */
export function Hint({
  children,
  testId,
  id,
}: {
  children: React.ReactNode;
  testId?: string;
  /** Set when a control points at this note through `aria-describedby`. */
  id?: string;
}) {
  return (
    <p className="text-micro-1 text-ev-micro-muted" data-testid={testId} id={id}>
      {children}
    </p>
  );
}

/** The label a control renders when it has no control to label — kept, not dropped. */
export function ControlLabel({ children }: { children: React.ReactNode }) {
  return <p className="text-[10px] text-text-secondary">{children}</p>;
}

/**
 * A select over a closed vocabulary, with a clear affordance when the key is optional.
 *
 * `items` are `{id, label}` because every vocabulary in this feature is one of two things:
 * a contract enum (whose ids are the wire values) or a catalogue (whose ids are server
 * ids). Neither needs a richer item shape, and a generic one would let a caller render a
 * label whose id is not what gets written.
 *
 * The clear affordance is the `Select` primitive's `isClearable`, not a local button any
 * more. This control used to render its own clear `Button` beside the select because the
 * primitive could not express one; that was the workaround the primitive gap forced, and
 * every consumer with an optional key would have had to reinvent it.
 */
export function SelectField({
  label,
  items,
  value,
  onChange,
  testId,
  clearable = true,
  clearLabel,
}: {
  label: string;
  items: { id: string; label: string }[];
  value: string | null;
  onChange: (id: string | null) => void;
  testId: string;
  /** `false` for a required, closed choice — a zone, a span, an arrangement. */
  clearable?: boolean;
  /** Overrides the default "Clear" copy where the consequence needs naming. */
  clearLabel?: string;
}) {
  const { t } = useI18n('entities');
  // `selectedKey` must be `null`, never `undefined` — undefined means
  // uncontrolled in react-stately, and a cleared value would keep displaying
  // its stale selection.
  const selectedKey = value ?? null;
  return (
    <div className="space-y-1" data-testid={testId}>
      <Select
        label={label}
        items={items}
        selectedKey={selectedKey}
        onSelectionChange={(key) => onChange(key == null ? null : String(key))}
        clearAction={
          clearable
            ? {
                label: clearLabel ?? t('VIEW_BUILDER.INSPECTOR.CLEAR_VALUE'),
                // The handle this control has always exposed, preserved exactly.
                testId: `${testId}-clear`,
              }
            : undefined
        }
      >
        {(item: { id: string; label: string }) => (
          <SelectItem id={item.id}>{item.label}</SelectItem>
        )}
      </Select>
    </div>
  );
}

/**
 * Which rung of the resolution ladder answers a role, as a chip.
 *
 * Rendered for `presentation` and `registry` only. `authored` gets no chip — a tag on the
 * author's own explicit choice is noise, and its absence is what makes the two that DO
 * appear mean something. `none` gets no chip either: the empty control already says it.
 */
export function ProvenanceTag({
  provenance,
  field,
  testId,
}: {
  provenance: Provenance;
  /** The field the fallback resolves to, when there is one to name. */
  field?: string | null;
  testId?: string;
}) {
  const { t } = useI18n('entities');
  if (provenance !== 'presentation' && provenance !== 'registry') return null;
  return (
    <span
      className={clsx(
        'inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-micro-2 font-extrabold uppercase',
        'border-[var(--surface-border)] bg-[var(--surface-bg)] text-ev-micro-muted'
      )}
      data-testid={testId}
      data-provenance={provenance}
    >
      {provenance === 'presentation'
        ? field
          ? t('VIEW_BUILDER.INSPECTOR.FROM_PRESENTATION_FIELD', { field })
          : t('VIEW_BUILDER.INSPECTOR.FROM_PRESENTATION')
        : t('VIEW_BUILDER.INSPECTOR.FROM_REGISTRY')}
    </span>
  );
}

/**
 * A single-field picker over the type's resolved fields.
 *
 * Three distinct empty states, because they mean three different things and collapsing
 * them is how an author comes to delete a correct binding:
 *
 * - `options === null` — the field set is **not knowable** (the capabilities document has
 *   not landed, or names no such type). The picker is absent and says so.
 * - `options === []` — the type resolved and enumerates nothing.
 * - a non-empty list — the vocabulary, with each field's declared type beside it.
 *
 * The LABEL renders in all three, because a bare sentence under nothing does not say which
 * role it is about — an unlabelled "no fields resolve" under the identity group could be
 * the title, the thumbnail or either badge list.
 *
 * ## A bound field the type does not resolve stays VISIBLE
 *
 * This is the drift case, and it is not hypothetical: a shipped `person` view binds its
 * title to `fullName` while the capabilities projection for `person` enumerates nine keys
 * that do not include it. Built from `options` alone the select had no matching item, so it
 * rendered EMPTY — with a clear button beside it. An author reads that as "nothing is
 * bound" and the one affordance offered deletes a binding the page is actually using.
 *
 * So the stored value is carried as its own option and named in a note. Same treatment as a
 * degrading renderer or an inert asset type: a value that is really there belongs on screen,
 * with the truth about it, rather than being silently invisible. `ENTITYVIEW-021` flags it
 * at save, and now the form says so first.
 */
export function FieldPicker({
  label,
  options,
  value,
  onChange,
  testId,
  allowClear = true,
}: {
  label: string;
  options: FieldOption[] | null;
  value: string | null;
  onChange: (field: string | null) => void;
  testId: string;
  allowClear?: boolean;
}) {
  const { t } = useI18n('entities');
  if (options === null || options.length === 0) {
    return (
      <div className="space-y-1">
        <ControlLabel>{label}</ControlLabel>
        <Hint testId={`${testId}-${options === null ? 'unknown' : 'empty'}`}>
          {t(
            options === null
              ? 'VIEW_BUILDER.INSPECTOR.FIELDS_UNKNOWN'
              : 'VIEW_BUILDER.INSPECTOR.FIELDS_NONE'
          )}
        </Hint>
      </div>
    );
  }
  const unresolved = value !== null && !options.some((option) => option.name === value);
  return (
    <>
      <SelectField
        label={label}
        items={[
          ...options.map((option) => ({
            id: option.name,
            label: option.type ? `${option.name} · ${option.type}` : option.name,
          })),
          ...(unresolved ? [{ id: value, label: value }] : []),
        ]}
        value={value}
        onChange={onChange}
        testId={testId}
        clearable={allowClear}
        clearLabel={t('VIEW_BUILDER.INSPECTOR.CLEAR_BINDING')}
      />
      {unresolved ? (
        <Hint testId={`${testId}-unresolved`}>
          {t('VIEW_BUILDER.INSPECTOR.FIELD_UNRESOLVED', { field: value })}
        </Hint>
      ) : null}
    </>
  );
}

/**
 * An ORDERED, removable list of field bindings — the AC's "removable rows".
 *
 * Order is content, not presentation: `subtitleBindings` compose in the order they are
 * listed and `badgeBindings` render in it, so the rows carry move controls rather than
 * being a set. A picker adds; each row removes itself.
 */
export function FieldRowList({
  label,
  options,
  values,
  onChange,
  testId,
  unresolvedKey = 'VIEW_BUILDER.INSPECTOR.ROWS_UNRESOLVED',
}: {
  label: string;
  options: FieldOption[] | null;
  values: readonly string[];
  onChange: (fields: string[]) => void;
  testId: string;
  /**
   * The note under rows the vocabulary does not resolve. The default says saving flags
   * them, which is true of a binding. A table column's list of alternatives is judged as
   * a whole, so its caller passes a note that does not promise a refusal.
   */
  unresolvedKey?: string;
}) {
  const { t } = useI18n('entities');
  const remaining = (options ?? []).filter((option) => !values.includes(option.name));
  // A row always shows its own field name, so unlike `FieldPicker` nothing is invisible
  // here — but the author still has no way to tell a resolved row from a drifted one.
  const unresolved =
    options === null ? [] : values.filter((field) => !options.some((o) => o.name === field));

  return (
    <div className="space-y-1.5" data-testid={testId}>
      <ControlLabel>{label}</ControlLabel>
      {values.length === 0 ? (
        <Hint testId={`${testId}-empty`}>{t('VIEW_BUILDER.INSPECTOR.NO_ROWS')}</Hint>
      ) : (
        <ul className="space-y-1">
          {values.map((field, index) => (
            <li
              key={field}
              className="flex items-center gap-1 rounded border border-[var(--surface-border)] bg-[var(--surface-bg)] px-1.5 py-1"
              data-testid={`${testId}-row-${field}`}
            >
              <span className="flex-1 truncate text-[10px] text-text">{field}</span>
              <Button
                variant="ghost"
                onPress={() => onChange(swap(values, index, index - 1))}
                isDisabled={index === 0}
                aria-label={t('VIEW_BUILDER.INSPECTOR.ROW_UP', { field })}
                data-testid={`${testId}-up-${field}`}
              >
                <span aria-hidden="true">{UP_GLYPH}</span>
              </Button>
              <Button
                variant="ghost"
                onPress={() => onChange(swap(values, index, index + 1))}
                isDisabled={index === values.length - 1}
                aria-label={t('VIEW_BUILDER.INSPECTOR.ROW_DOWN', { field })}
                data-testid={`${testId}-down-${field}`}
              >
                <span aria-hidden="true">{DOWN_GLYPH}</span>
              </Button>
              <Button
                variant="ghost"
                onPress={() => onChange(values.filter((_, i) => i !== index))}
                aria-label={t('VIEW_BUILDER.INSPECTOR.ROW_REMOVE', { field })}
                data-testid={`${testId}-remove-${field}`}
              >
                <span aria-hidden="true">{REMOVE_GLYPH}</span>
              </Button>
            </li>
          ))}
        </ul>
      )}
      {unresolved.length > 0 ? (
        <Hint testId={`${testId}-unresolved`}>
          {t(unresolvedKey, { fields: unresolved.join(', ') })}
        </Hint>
      ) : null}
      {options === null ? (
        <Hint testId={`${testId}-unknown`}>{t('VIEW_BUILDER.INSPECTOR.FIELDS_UNKNOWN')}</Hint>
      ) : options.length === 0 ? (
        /*
          The type resolved and enumerates NOTHING. Distinct from "not knowable" above and
          from "every field is already a row" below: only this one means there is no
          vocabulary to add from, which is a fact about the type rather than about the list.
        */
        <Hint testId={`${testId}-none`}>{t('VIEW_BUILDER.INSPECTOR.FIELDS_NONE')}</Hint>
      ) : remaining.length > 0 ? (
        <Field testId={`${testId}-add`}>
          {/*
            NOT a `SelectField`: this is a command, not a value. It has no selection to
            display and nothing to clear — picking a field appends a row and the control
            goes back to empty, which is why `selectedKey` is left uncontrolled here and
            controlled everywhere else.
          */}
          <Select
            label={t('VIEW_BUILDER.INSPECTOR.ADD_ROW')}
            items={remaining.map((option) => ({ id: option.name, label: option.name }))}
            selectedKey={undefined}
            onSelectionChange={(key) => {
              if (key == null) return;
              onChange([...values, String(key)]);
            }}
          >
            {(item: { id: string; label: string }) => (
              <SelectItem id={item.id}>{item.label}</SelectItem>
            )}
          </Select>
        </Field>
      ) : (
        <Hint testId={`${testId}-exhausted`}>{t('VIEW_BUILDER.INSPECTOR.ROWS_EXHAUSTED')}</Hint>
      )}
    </div>
  );
}

/** Decorative glyphs, kept out of the locale strings and `aria-hidden` at every use. */
const UP_GLYPH = '\u2191';
const DOWN_GLYPH = '\u2193';
const REMOVE_GLYPH = '\u2715';

function swap(values: readonly string[], from: number, to: number): string[] {
  if (to < 0 || to >= values.length) return [...values];
  const next = [...values];
  [next[from], next[to]] = [next[to], next[from]];
  return next;
}
