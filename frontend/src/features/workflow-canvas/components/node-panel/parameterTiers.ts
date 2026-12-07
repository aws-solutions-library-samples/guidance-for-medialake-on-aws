/**
 * Where each parameter goes in the Parameters tab, from the draft.
 *
 * Each rendered parameter of the version is placed, in this order:
 *
 * 1. `derived` → not a box: a derived line inside the `shownUnder` box.
 * 2. `visible_when` false (older versions) → hidden, as today.
 * 3. `applies_when` false, or an external fact (a model capability fixing it, supplied
 *    by the caller, which holds the model list) → a Fixed fact box, in Required if the
 *    parameter is statically required, else in its section.
 * 4. Required now (`required`, or `required_when` holds) → Required, tier **Must set**
 *    (no default) or **Pre-filled** (a default).
 * 5. Otherwise → its `section`, or "Other options".
 *
 * Group children are not placed in groups of their own: they stay inside their group's
 * box, and the same rules apply to each against the group's value object. A group
 * counts as Must set while any required child is empty.
 *
 * The result lists the groups in render order: Required first, then the node's
 * declared sections in manifest order, then "Other options"; empty groups are dropped.
 */

import {
  parameterDefaults,
  type GroupFieldDescriptor,
  type NodeFieldDescriptor,
  type NodeSection,
} from '../../api/nodeTypes';
import { isFieldVisible } from '../../utils/fieldVisibility';
import { derive, evaluateOrNull, parseDerived } from '../../utils/nodeConditions';

export const REQUIRED_GROUP = 'required';
export const OTHER_GROUP = 'other';

export type Placement =
  | { kind: 'derived'; shownUnder: string; value: unknown; reason: string }
  | { kind: 'hidden' }
  | {
      kind: 'fact';
      group: string;
      source: 'applies_when' | 'external';
      /** The manifest's `not_applicable_reason`, or the caller's fact text. */
      reason: string | null;
    }
  | {
      kind: 'required';
      tier: 'must-set' | 'pre-filled';
      /** Required by `required_when`, not statically. */
      conditional: boolean;
      /** The value is not empty. */
      satisfied: boolean;
    }
  | { kind: 'optional'; group: string };

export interface TierGroup {
  /** `required`, a section id, or `other`. */
  id: string;
  /** The section's title; `null` for Required and Other options, which the UI names. */
  title: string | null;
  names: string[];
}

export interface TierResult {
  placements: Map<string, Placement>;
  groups: TierGroup[];
}

export interface TierOptions {
  sections?: readonly NodeSection[];
  /** Parameters the caller knows to be fixed (a model capability), with the fact's text. */
  externalFacts?: ReadonlyMap<string, string>;
}

/** Empty for the purpose of "required and not set": absent, null, blank text, an empty list. */
export function isEmptyValue(value: unknown): boolean {
  if (value === undefined || value === null) return true;
  if (typeof value === 'string') return value.trim() === '';
  if (Array.isArray(value)) return value.length === 0;
  return false;
}

function hasDefault(p: NodeFieldDescriptor): boolean {
  return p.default !== undefined && p.default !== null;
}

function context(p: NodeFieldDescriptor): Record<string, unknown> {
  return { parameter: p.name };
}

function place(
  p: NodeFieldDescriptor,
  values: Record<string, unknown>,
  defaults: Record<string, unknown>,
  declaredSections: ReadonlySet<string>,
  externalFacts: ReadonlyMap<string, string> | undefined
): Placement {
  if (p.derived !== undefined && p.derived !== null) {
    try {
      const spec = parseDerived(p.derived);
      const { value, reason } = derive(spec, values, defaults);
      return { kind: 'derived', shownUnder: spec.shownUnder ?? p.name, value, reason };
    } catch {
      // A malformed derived spec: show the parameter as an ordinary control.
    }
  }

  if (!isFieldVisible(p, { ...defaults, ...values })) return { kind: 'hidden' };

  const section = p.section && declaredSections.has(p.section) ? p.section : OTHER_GROUP;
  const homeGroup = p.required ? REQUIRED_GROUP : section;

  if (p.appliesWhen !== undefined && p.appliesWhen !== null) {
    const applies = evaluateOrNull(p.appliesWhen, values, defaults, context(p));
    if (applies === false) {
      return {
        kind: 'fact',
        group: homeGroup,
        source: 'applies_when',
        reason: p.notApplicableReason ?? null,
      };
    }
  }

  const external = externalFacts?.get(p.name);
  if (external !== undefined) {
    return { kind: 'fact', group: homeGroup, source: 'external', reason: external };
  }

  const conditional =
    !p.required &&
    p.requiredWhen !== undefined &&
    p.requiredWhen !== null &&
    evaluateOrNull(p.requiredWhen, values, defaults, context(p)) === true;

  if (p.required || conditional) {
    const satisfied =
      p.type === 'group'
        ? !groupHasMissingChild(p as GroupFieldDescriptor, values[p.name])
        : !isEmptyValue(values[p.name]);
    return {
      kind: 'required',
      tier: hasDefault(p) ? 'pre-filled' : 'must-set',
      conditional,
      satisfied,
    };
  }

  return { kind: 'optional', group: section };
}

/** Place every rendered parameter of a version and list the groups in render order. */
export function assignTiers(
  parameters: readonly NodeFieldDescriptor[],
  values: Record<string, unknown>,
  options: TierOptions = {}
): TierResult {
  const sections = options.sections ?? [];
  const declared = new Set(sections.map((s) => s.id));
  const defaults = parameterDefaults(parameters);
  const placements = new Map<string, Placement>();
  const members = new Map<string, string[]>();

  for (const p of parameters) {
    if (p.inputMode === 'wired') continue;
    const placement = place(p, values, defaults, declared, options.externalFacts);
    placements.set(p.name, placement);
    if (placement.kind === 'derived' || placement.kind === 'hidden') continue;
    const group = placement.kind === 'required' ? REQUIRED_GROUP : placement.group;
    members.set(group, [...(members.get(group) ?? []), p.name]);
  }

  const groups: TierGroup[] = [];
  const push = (id: string, title: string | null) => {
    const names = members.get(id);
    if (names && names.length > 0) groups.push({ id, title, names });
  };
  push(REQUIRED_GROUP, null);
  for (const s of sections) push(s.id, s.title);
  push(OTHER_GROUP, null);

  return { placements, groups };
}

/** Placements for a group's children, against the group's own value object. */
export function assignChildTiers(
  group: GroupFieldDescriptor,
  groupValue: unknown
): Map<string, Placement> {
  const values =
    groupValue && typeof groupValue === 'object' && !Array.isArray(groupValue)
      ? (groupValue as Record<string, unknown>)
      : {};
  const defaults = parameterDefaults(group.children);
  const out = new Map<string, Placement>();
  for (const child of group.children) {
    if (child.inputMode === 'wired') continue;
    // Children have no sections of their own.
    out.set(child.name, place(child, values, defaults, new Set(), undefined));
  }
  return out;
}

/** A group counts as Must set while any child that is required now is empty. */
export function groupHasMissingChild(group: GroupFieldDescriptor, groupValue: unknown): boolean {
  for (const placement of assignChildTiers(group, groupValue).values()) {
    if (placement.kind === 'required' && !placement.satisfied) return true;
  }
  return false;
}

/** Which group a parameter is shown in, for error jumps; `null` when it is not shown. */
export function groupOf(tiers: TierResult, name: string): string | null {
  const placement = tiers.placements.get(name);
  if (!placement || placement.kind === 'hidden') return null;
  if (placement.kind === 'derived') return groupOf(tiers, placement.shownUnder);
  return tiers.groups.find((g) => g.names.includes(name))?.id ?? null;
}
