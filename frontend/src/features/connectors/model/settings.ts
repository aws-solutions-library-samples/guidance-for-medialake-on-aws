/**
 * A connector's settings, read through its type's declaration.
 *
 * Every surface that shows, sends or edits settings goes through here, so none of them
 * knows a connector type: the wizard sends what the node settings form emits, the edit
 * dialog sends a JSON merge patch over the stored settings, and the cards, list and
 * detail page render rows labelled by the declaration.
 */

import type { NodeFieldDescriptor, SelectOption } from '@/features/workflow-canvas/api/nodeTypes';
import { compactFormValues, isEmptyFormValue } from '@/features/workflow-canvas/utils/formValues';
import { manifestAwareT, type TranslateFn } from '@/features/workflow-canvas/utils/manifestText';
import type {
  Capability,
  Connector,
  ConnectorDeclaration,
  ConnectorSettings,
  ConnectorTypeEntry,
} from '../types';

type Values = Record<string, unknown>;

function isPlainObject(value: unknown): value is Values {
  return !!value && typeof value === 'object' && !Array.isArray(value);
}

function childrenOf(field: NodeFieldDescriptor): NodeFieldDescriptor[] {
  return field.type === 'group' ? (field.children ?? []) : [];
}

/** Whether the version a connector runs declares `capability` (no type is assumed to). */
export function hasCapability(
  connector: Pick<Connector, 'capabilities'> | null | undefined,
  capability: Capability
): boolean {
  return (connector?.capabilities ?? []).includes(capability);
}

/** The catalog entry for a connector type, when the catalog lists it. */
export function catalogEntryFor(
  catalog: readonly ConnectorTypeEntry[] | undefined,
  connectorType: string | undefined
): ConnectorTypeEntry | undefined {
  return catalog?.find((entry) => entry.connectorType === connectorType);
}

/**
 * A connector type's display name: the catalog entry's `displayName`, else its package
 * name, else the type. The catalog is the only source — the frontend keeps no list of
 * types, so a type it has never heard of reads as the catalog describes it.
 */
export function connectorTypeLabel(
  connectorType: string,
  entry?: Pick<ConnectorTypeEntry, 'name' | 'displayName'>
): string {
  return entry?.displayName || entry?.name || connectorType;
}

/** A connector type's one-line description, as the catalog describes it. */
export function connectorTypeDescription(entry?: Pick<ConnectorTypeEntry, 'description'>): string {
  return entry?.description ?? '';
}

/**
 * The settings as the service should receive them: what the form emitted, with every
 * emptied field and every blank optional group left out (not set), at every depth.
 */
export function settingsForRequest(
  parameters: readonly NodeFieldDescriptor[],
  values: ConnectorSettings
): ConnectorSettings {
  return compactFormValues(parameters, values);
}

/**
 * The parameters a connector's settings are shown by: the declared ones, or — for a
 * connector whose version declares none — one plain row per stored setting, named by
 * its key, so a setting is never hidden just because nothing describes it.
 */
export function displayParameters(
  declaration: Pick<ConnectorDeclaration, 'parameters'> | null | undefined,
  config: ConnectorSettings | null | undefined
): NodeFieldDescriptor[] {
  if (declaration?.parameters?.length) return declaration.parameters;
  return Object.keys(config ?? {}).map(
    (name) => ({ name, type: 'text', label: name, required: false }) as NodeFieldDescriptor
  );
}

/**
 * The connector's identity: the top-level parameters fixed at create
 * (`immutableParameters`), in the declaration's order — an S3 connector's bucket,
 * region, account, prefix, access role and uploads.
 */
export function identityParameters(
  declaration: Pick<ConnectorDeclaration, 'parameters' | 'immutableParameters'> | null | undefined
): NodeFieldDescriptor[] {
  const fixed = new Set(declaration?.immutableParameters ?? []);
  return (declaration?.parameters ?? []).filter((field) => fixed.has(field.name));
}

// ---------------------------------------------------------------------------
// Settings typed back after the customer-side setup (`setup.outputs`)
// ---------------------------------------------------------------------------

/**
 * The names of the settings the type's `setup` says the customer types back after they
 * deploy their side (`setup.outputs`). Empty for a type without `setup`.
 */
export function setupOutputNames(
  declaration: Pick<ConnectorDeclaration, 'setup'> | null | undefined
): string[] {
  return [...(declaration?.setup?.outputs ?? [])];
}

/** The parameters with each named one made optional (the form then asks nothing of it). */
export function withOptionalParameters(
  parameters: readonly NodeFieldDescriptor[],
  names: readonly string[]
): NodeFieldDescriptor[] {
  if (names.length === 0) return [...parameters];
  const optional = new Set(names);
  return parameters.map((field) =>
    optional.has(field.name) ? ({ ...field, required: false } as NodeFieldDescriptor) : field
  );
}

/**
 * The JSON Schema with each named top-level setting dropped from `required`. The server
 * does the same (`with_optional_outputs`) for the settings a customer types back later.
 */
export function withOptionalSchema(
  schema: Record<string, unknown> | null | undefined,
  names: readonly string[]
): Record<string, unknown> | null {
  if (!schema) return null;
  const required = schema.required;
  if (names.length === 0 || !Array.isArray(required)) return schema;
  const optional = new Set(names);
  return { ...schema, required: required.filter((name) => !optional.has(String(name))) };
}

/**
 * What the create wizard asks for: every declared parameter except the settings typed back
 * after the setup. Those are not rendered, not sent and not validated at create.
 */
export function createParameters(
  declaration: Pick<ConnectorDeclaration, 'parameters' | 'setup'> | null | undefined
): NodeFieldDescriptor[] {
  const later = new Set(setupOutputNames(declaration));
  return (declaration?.parameters ?? []).filter((field) => !later.has(field.name));
}

/** The settings without the named top-level ones. */
export function withoutSettings(
  config: ConnectorSettings,
  names: readonly string[]
): ConnectorSettings {
  if (names.length === 0) return config;
  const drop = new Set(names);
  return Object.fromEntries(Object.entries(config).filter(([name]) => !drop.has(name)));
}

/** A JSON merge patch (RFC 7386) applied: objects merge, `null` removes, the rest replaces. */
export function applyMergePatch(target: unknown, patch: unknown): unknown {
  if (!isPlainObject(patch)) return patch;
  const out: Values = isPlainObject(target) ? { ...target } : {};
  for (const [key, value] of Object.entries(patch)) {
    if (value === null) delete out[key];
    else out[key] = applyMergePatch(out[key], value);
  }
  return out;
}

/** A group's value for a merge patch: `null` for a child that was set and is now cleared. */
function groupPatch(children: readonly NodeFieldDescriptor[], stored: unknown, current: Values) {
  const out: Values = { ...current };
  if (!isPlainObject(stored)) return out;
  for (const child of children) {
    const before = stored[child.name];
    const after = out[child.name];
    if (after === undefined) {
      // Merging would keep the stored child; null is what clears it.
      if (before !== undefined && before !== null) out[child.name] = null;
    } else if (child.type === 'group' && isPlainObject(after)) {
      out[child.name] = groupPatch(childrenOf(child), before, after);
    }
  }
  return out;
}

/**
 * The `config` merge patch an edit sends: every mutable top-level parameter's current
 * value, and `null` for one the person cleared (it returns to its default). Immutable
 * settings are never sent. Inside a group, a child that was set and is now cleared is
 * sent as `null` too — a merge patch would otherwise keep the stored child.
 */
export function settingsPatch(
  declaration: Pick<ConnectorDeclaration, 'parameters' | 'immutableParameters'>,
  stored: ConnectorSettings | null | undefined,
  current: ConnectorSettings
): Values {
  const fixed = new Set(declaration.immutableParameters);
  const before = stored ?? {};
  const after = settingsForRequest(declaration.parameters, current);
  const patch: Values = {};
  for (const field of declaration.parameters) {
    if (fixed.has(field.name)) continue;
    const value = after[field.name];
    if (value === undefined) {
      const previous = before[field.name];
      if (previous !== undefined && previous !== null) patch[field.name] = null;
      continue;
    }
    patch[field.name] =
      field.type === 'group' && isPlainObject(value)
        ? groupPatch(childrenOf(field), before[field.name], value)
        : value;
  }
  return patch;
}

// ---------------------------------------------------------------------------
// Display rows
// ---------------------------------------------------------------------------

/** How one setting reads: text, a list (one chip per entry), nested rows, or not set. */
export type SettingValue =
  | { kind: 'text'; text: string }
  | { kind: 'list'; items: string[] }
  | { kind: 'group'; rows: SettingRow[] }
  | { kind: 'empty' };

export interface SettingRow {
  /** Dotted path of the setting (`prefixFilter.include`). */
  path: string;
  label: string;
  field: NodeFieldDescriptor;
  /** The stored value, for a renderer that resolves it further (an option label). */
  raw: unknown;
  value: SettingValue;
}

export interface SettingRowsOptions {
  /** The namespace-bound translate function; manifest text passes through it verbatim. */
  t: TranslateFn;
  /**
   * Which empty settings to leave out: `optional` (a review of what will be sent),
   * `all` (a compact identity), or `none` (a full settings table).
   */
  skipEmpty?: 'optional' | 'all' | 'none';
}

function scalarText(value: unknown): string {
  if (typeof value === 'string') return value;
  if (typeof value === 'number' || typeof value === 'bigint') return String(value);
  return JSON.stringify(value);
}

function optionLabel(options: readonly SelectOption[] | undefined, value: unknown, t: TranslateFn) {
  const match = options?.find((option) => option.value === String(value));
  return match ? t(match.label) : scalarText(value);
}

function settingValue(
  field: NodeFieldDescriptor,
  raw: unknown,
  options: SettingRowsOptions & { path: string }
): SettingValue {
  const t = manifestAwareT(options.t);
  if (field.type === 'group' && isPlainObject(raw)) {
    const rows = settingRows(childrenOf(field), raw, { ...options, prefix: options.path });
    return rows.length > 0 ? { kind: 'group', rows } : { kind: 'empty' };
  }
  if (Array.isArray(raw)) {
    const fieldOptions = field.type === 'multiselect' ? field.options : undefined;
    return {
      kind: 'list',
      items: raw.map((item) =>
        fieldOptions ? optionLabel(fieldOptions, item, t) : scalarText(item)
      ),
    };
  }
  if (field.type === 'select') return { kind: 'text', text: optionLabel(field.options, raw, t) };
  if (typeof raw === 'boolean') {
    return { kind: 'text', text: options.t(raw ? 'common:LABELS.YES' : 'common:LABELS.NO') };
  }
  return { kind: 'text', text: scalarText(raw) };
}

/** Whether ``field`` applies under ``values``, as the form decides whether to show it. */
function applies(field: NodeFieldDescriptor, values: ConnectorSettings): boolean {
  const when = (field as { visibleWhen?: { field: string; equals: unknown } }).visibleWhen;
  return !when || values[when.field] === when.equals;
}

/**
 * One row per parameter, labelled by the declaration, valued from `config` — nested for
 * groups. Option values read as their option labels, lists as one entry per item. A
 * setting that does not apply (its `visibleWhen` sibling holds another value) has no
 * row, as the form shows no field for it.
 */
export function settingRows(
  parameters: readonly NodeFieldDescriptor[],
  config: ConnectorSettings | null | undefined,
  options: SettingRowsOptions & { prefix?: string }
): SettingRow[] {
  const t = manifestAwareT(options.t);
  const skip = options.skipEmpty ?? 'none';
  const values = config ?? {};
  const rows: SettingRow[] = [];
  for (const field of parameters) {
    if (!applies(field, values)) continue;
    const path = options.prefix ? `${options.prefix}.${field.name}` : field.name;
    const raw = values[field.name];
    const empty = isEmptyFormValue(raw);
    if (empty && (skip === 'all' || (skip === 'optional' && !field.required))) continue;
    const value: SettingValue = empty
      ? { kind: 'empty' }
      : settingValue(field, raw, { ...options, path });
    if (value.kind === 'empty' && skip === 'all') continue;
    rows.push({ path, label: t(field.label), field, raw, value });
  }
  return rows;
}

// ---------------------------------------------------------------------------
// Refusals
// ---------------------------------------------------------------------------

/** One problem the service named (`details: [{field, message, reason?}]`). */
export interface SettingProblem {
  field: string;
  message: string;
  /** A machine-readable reason (a declared integration check's refusal), when given. */
  reason?: string;
}

/** The `{field, message, reason}` problems an API refusal carries (`error.details`), if any. */
export function refusalProblems(error: unknown): SettingProblem[] {
  const details = (error as { details?: unknown } | null | undefined)?.details;
  if (!Array.isArray(details)) return [];
  return details.flatMap((detail) => {
    if (!detail || typeof detail !== 'object') return [];
    const { field, message, reason } = detail as {
      field?: unknown;
      message?: unknown;
      reason?: unknown;
    };
    if (typeof message !== 'string' || message.trim() === '') return [];
    const problem: SettingProblem = { field: typeof field === 'string' ? field : '', message };
    if (typeof reason === 'string' && reason) problem.reason = reason;
    return [problem];
  });
}

/**
 * Problems with a reason read in the user's language: an integration check's refusal
 * (`MISSING`, `SAME_INTEGRATION`, a connection probe's reason) has its own copy under
 * `settings:CONNECTORS.INTEGRATION_CHECK`; anything else keeps the server's message.
 */
export function translatedProblems(
  problems: readonly SettingProblem[],
  t: (key: string, options?: Record<string, unknown>) => string
): SettingProblem[] {
  return problems.map((problem) => {
    if (!problem.reason) return problem;
    const key = `CONNECTORS.INTEGRATION_CHECK.${problem.reason}`;
    const text = t(`settings:${key}`, { defaultValue: '' });
    return text && text !== key && text !== `settings:${key}`
      ? { ...problem, message: text }
      : problem;
  });
}

/** Every field path a declaration renders (`prefixFilter`, `prefixFilter.include`, …). */
function fieldPaths(parameters: readonly NodeFieldDescriptor[], prefix = ''): string[] {
  return parameters.flatMap((field) => {
    const path = prefix ? `${prefix}.${field.name}` : field.name;
    return [path, ...fieldPaths(childrenOf(field), path)];
  });
}

/**
 * Split a refusal's problems into those a field can show beside itself — keyed by the
 * deepest rendered field the problem's path falls under (`prefixFilter.include.0` →
 * `prefixFilter.include`) — and the rest, shown as a list.
 */
export function problemsByField(
  parameters: readonly NodeFieldDescriptor[],
  problems: readonly SettingProblem[]
): { byField: Record<string, string>; unplaced: SettingProblem[] } {
  // A server path may be prefixed with the body key (`config.bucketName`).
  const paths = fieldPaths(parameters).sort((a, b) => b.length - a.length);
  const byField: Record<string, string> = {};
  const unplaced: SettingProblem[] = [];
  for (const problem of problems) {
    const raw = problem.field.replace(/^config\./, '');
    const match = paths.find((path) => raw === path || raw.startsWith(`${path}.`));
    if (!match) unplaced.push(problem);
    else byField[match] = byField[match] ? `${byField[match]} ${problem.message}` : problem.message;
  }
  return { byField, unplaced };
}
