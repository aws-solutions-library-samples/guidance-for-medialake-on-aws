/**
 * What the settings form's values MEAN, as opposed to what its controls hold.
 *
 * A control holds a representation of "nothing": an emptied text input holds `''`, an
 * untouched optional group holds `{}` (or `{key: '', value: ''}` once someone typed and
 * cleared it). The schema the values are validated against means something stricter —
 * an optional property is either absent or a valid value — so an optional Flow-tag group
 * left blank failed its own required children, and an optional pattern-checked text
 * field emptied after typing failed its pattern. These helpers read the controls'
 * "nothing" as the schema's "absent".
 */

import type { NodeFieldDescriptor } from '../api/nodeTypes';

type Values = Record<string, unknown>;

function isPlainObject(value: unknown): value is Values {
  return !!value && typeof value === 'object' && !Array.isArray(value);
}

function childrenOf(field: NodeFieldDescriptor): NodeFieldDescriptor[] {
  return field.type === 'group' ? (field.children ?? []) : [];
}

/**
 * Whether a form value holds nothing: absent, `null`, `''`, an empty list, or an
 * object whose every value holds nothing. `0` and `false` are values.
 */
export function isEmptyFormValue(value: unknown): boolean {
  if (value === undefined || value === null || value === '') return true;
  if (Array.isArray(value)) return value.length === 0;
  if (isPlainObject(value)) return Object.values(value).every(isEmptyFormValue);
  return false;
}

/** A group a person may leave out entirely: optional, single (not a list of groups). */
function isOptionalGroup(field: NodeFieldDescriptor): boolean {
  return field.type === 'group' && !field.required && !(field as { array?: boolean }).array;
}

/**
 * The values without the optional groups that hold nothing, at every depth.
 *
 * What NodeForm emits: an optional group the person did not fill in is not set,
 * rather than set to an object of empty strings that fails its required children.
 */
export function pruneEmptyOptionalGroups(
  fields: readonly NodeFieldDescriptor[],
  values: Values
): Values {
  let out: Values | null = null;
  for (const field of fields) {
    if (field.type !== 'group' || !(field.name in values)) continue;
    const current = values[field.name];
    let next: unknown = current;
    if (isOptionalGroup(field) && isEmptyFormValue(current)) {
      out ??= { ...values };
      delete out[field.name];
      continue;
    }
    if (isPlainObject(current)) {
      next = pruneEmptyOptionalGroups(childrenOf(field), current);
    }
    if (next !== current) {
      out ??= { ...values };
      out[field.name] = next;
    }
  }
  return out ?? values;
}

/**
 * The values as the schema should judge them: every `''` and every `null` (unless the
 * parameter is `nullable`) left out, and every optional group that holds nothing left
 * out, at every depth.
 *
 * Empty lists stay: `[]` is a value (no include patterns), not an absence.
 */
export function compactFormValues(fields: readonly NodeFieldDescriptor[], values: Values): Values {
  const pruned = pruneEmptyOptionalGroups(fields, values);
  const byName = new Map(fields.map((field) => [field.name, field]));
  const out: Values = {};
  for (const [name, value] of Object.entries(pruned)) {
    const field = byName.get(name);
    if (value === undefined || value === '') continue;
    // `null` is "not set" unless the parameter declares null as a value of its own.
    if (value === null && !field?.nullable) continue;
    if (field?.type === 'group' && isPlainObject(value)) {
      out[name] = compactFormValues(childrenOf(field), value);
      continue;
    }
    out[name] = value;
  }
  return out;
}

/**
 * The fields whose options depend on `name` (`depends_on`): what to clear when it
 * changes, because their value was chosen from a list `name` scoped.
 */
export function dependentFields(
  fields: readonly NodeFieldDescriptor[],
  name: string
): NodeFieldDescriptor[] {
  return fields.filter((field) => (field as { dependsOn?: string }).dependsOn === name);
}

/**
 * Apply `updates` to `values`, clearing every field that depends on a changed one —
 * unless the same update sets it (a pick that fills its own dependents).
 *
 * A multiselect clears to `[]`, anything else to unset. Only an actual change
 * clears: choosing the same integration again keeps the Source chosen from it.
 */
export function applyFieldUpdates(
  fields: readonly NodeFieldDescriptor[],
  values: Values,
  updates: Values
): Values {
  const next: Values = { ...values, ...updates };
  for (const [name, value] of Object.entries(updates)) {
    if (Object.is(values[name], value)) continue;
    for (const dependent of dependentFields(fields, name)) {
      if (dependent.name in updates) continue;
      next[dependent.name] = dependent.type === 'multiselect' ? [] : undefined;
    }
  }
  return next;
}
