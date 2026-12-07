/**
 * Dynamic Output Engine
 *
 * Recomputes output handles when a node's field configuration changes,
 * supporting both field-driven (array of cases) and count-driven (numeric) modes.
 */

import type { DynamicOutput } from '../types';

/**
 * Specification for dynamically generated output handles.
 */
export interface DynamicOutputSpec {
  enabled: boolean;
  mode: 'field_driven' | 'count_driven';
  sourceField: string;
  outputTemplate: {
    namePrefix: string;
    /** field_driven: key in source array objects to derive handle name */
    nameFrom?: string;
    /** count_driven: pattern with {index} placeholder, e.g. "branch_{index}" */
    namePattern?: string;
    types: string[];
    /** field_driven: key in source array objects to derive label */
    labelFrom?: string;
    /** count_driven: pattern with {index} placeholder */
    labelPattern?: string;
  };
  minOutputs: number;
  maxOutputs: number;
  /** Handle names that always exist regardless of dynamic computation (e.g., "default"). */
  staticOutputs: string[];
}

/**
 * Parse a raw dynamic-output spec (from the node catalog
 * `connections.dynamic_outputs`) into the camelCase {@link DynamicOutputSpec}.
 *
 * The catalog API returns the `connections` object as an opaque passthrough
 * dict, so its nested keys arrive in snake_case (`source_field`,
 * `output_template`, `name_prefix`, …). This reader accepts either casing and
 * returns `undefined` when the spec is absent or disabled.
 */
export function parseDynamicOutputSpec(raw: unknown): DynamicOutputSpec | undefined {
  if (!raw || typeof raw !== 'object') return undefined;
  const r = raw as Record<string, unknown>;
  const tmpl = (r.output_template ?? r.outputTemplate) as Record<string, unknown> | undefined;
  if (r.enabled !== true || !tmpl) return undefined;

  const pick = <T>(o: Record<string, unknown>, snake: string, camel: string): T | undefined =>
    (o[snake] ?? o[camel]) as T | undefined;

  return {
    enabled: true,
    mode: pick<'field_driven' | 'count_driven'>(r, 'mode', 'mode') ?? 'field_driven',
    sourceField: pick<string>(r, 'source_field', 'sourceField') ?? '',
    outputTemplate: {
      namePrefix: pick<string>(tmpl, 'name_prefix', 'namePrefix') ?? '',
      nameFrom: pick<string>(tmpl, 'name_from', 'nameFrom'),
      namePattern: pick<string>(tmpl, 'name_pattern', 'namePattern'),
      types: pick<string[]>(tmpl, 'types', 'types') ?? ['any'],
      labelFrom: pick<string>(tmpl, 'label_from', 'labelFrom'),
      labelPattern: pick<string>(tmpl, 'label_pattern', 'labelPattern'),
    },
    minOutputs: pick<number>(r, 'min_outputs', 'minOutputs') ?? 0,
    maxOutputs: pick<number>(r, 'max_outputs', 'maxOutputs') ?? 20,
    staticOutputs: pick<string[]>(r, 'static_outputs', 'staticOutputs') ?? [],
  };
}

/**
 * Sanitize a raw string into a valid handle ID.
 *
 * 1. Convert to lowercase
 * 2. Replace any character that is not a-z, 0-9, underscore, or hyphen with underscore
 * 3. Truncate to 32 characters
 * 4. Remove leading/trailing underscores and hyphens
 */
export function sanitizeName(raw: string): string {
  return raw
    .toLowerCase()
    .replace(/[^a-z0-9_-]/g, '_')
    .slice(0, 32)
    .replace(/^[_-]+/, '')
    .replace(/[_-]+$/, '');
}

/**
 * Recompute dynamic outputs from spec and current field values.
 *
 * - field_driven: one output per item in the source array
 * - count_driven: numbered outputs from 1..count
 *
 * Output count is always clamped to [0, spec.maxOutputs].
 * Handle IDs are sanitized via sanitizeName().
 */
export function recomputeDynamicOutputs(
  spec: DynamicOutputSpec,
  configuration: Record<string, unknown>
): DynamicOutput[] {
  if (!spec.enabled) {
    return [];
  }

  const sourceValue = configuration[spec.sourceField];

  if (spec.mode === 'field_driven') {
    return computeFieldDriven(spec, sourceValue);
  }

  if (spec.mode === 'count_driven') {
    return computeCountDriven(spec, sourceValue);
  }

  return [];
}

/**
 * Generate one output per item in the source array.
 */
function computeFieldDriven(spec: DynamicOutputSpec, sourceValue: unknown): DynamicOutput[] {
  if (!Array.isArray(sourceValue)) {
    return [];
  }

  const limit = Math.min(sourceValue.length, spec.maxOutputs);
  const outputs: DynamicOutput[] = [];

  for (let i = 0; i < limit; i++) {
    const item = sourceValue[i] as Record<string, unknown> | undefined;
    if (item == null || typeof item !== 'object') {
      continue;
    }

    const rawName = spec.outputTemplate.nameFrom
      ? String(item[spec.outputTemplate.nameFrom] ?? '')
      : '';

    if (!rawName) {
      continue;
    }

    const id = spec.outputTemplate.namePrefix + sanitizeName(rawName);
    const label = spec.outputTemplate.labelFrom
      ? String(item[spec.outputTemplate.labelFrom] ?? rawName)
      : rawName;
    const matchValue = rawName;

    outputs.push({ id, label, matchValue });
  }

  return outputs;
}

/**
 * Generate numbered outputs from 1 to count.
 */
function computeCountDriven(spec: DynamicOutputSpec, sourceValue: unknown): DynamicOutput[] {
  const rawCount = Number(sourceValue) || 0;
  const count = Math.max(0, Math.min(rawCount, spec.maxOutputs));

  const outputs: DynamicOutput[] = [];

  for (let i = 1; i <= count; i++) {
    const indexStr = String(i);
    const id = (spec.outputTemplate.namePattern ?? `output_${indexStr}`).replace(
      '{index}',
      indexStr
    );
    const label = (spec.outputTemplate.labelPattern ?? `Output ${indexStr}`).replace(
      '{index}',
      indexStr
    );
    const matchValue = indexStr;

    outputs.push({ id, label, matchValue });
  }

  return outputs;
}
