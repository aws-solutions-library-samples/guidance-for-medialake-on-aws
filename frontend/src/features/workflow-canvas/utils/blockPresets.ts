/**
 * Applying a block preset — and saving the current settings as one.
 *
 * A block preset gives each member, in order:
 *
 *   1. a referenced NODE preset, if it names one — reused, never copied, so a
 *      change to that node preset reaches every block preset built on it;
 *   2. its own partial `configuration` overlay.
 *
 * Wiring is never touched. A block preset cannot hold a `{{nodes.…}}` value (the
 * server refuses one), and a node preset sometimes does — `load-output`'s
 * presets hard-code `{{nodes.manual_trigger.output.asset_id}}` — so any field
 * whose CURRENT value is a reference keeps it, and any reference a node preset
 * would write is skipped. The member stays connected to what it was connected to.
 *
 * Pure apart from the injected `fetchNodePreset`, so the planning is testable
 * without the API.
 */

import { applyPresetConfiguration } from '../api/presetTypes';
import type { Block, BlockPreset, BlockPresetMember, NodePresetRef } from '../api/blockHooks';
import type { PresetOrigin } from '../api/presetTypes';

const REFERENCE = /\{\{\s*nodes\./;

export function isWiring(value: unknown): boolean {
  return REFERENCE.test(JSON.stringify(value ?? null));
}

export interface ResolvedNodePreset {
  presetId: string;
  version: string | null;
  origin: PresetOrigin;
  partial: boolean;
  configuration: Record<string, unknown>;
}

export type FetchNodePreset = (nodeType: string, ref: NodePresetRef) => Promise<ResolvedNodePreset>;

/** The slice of a placed member this module reads. */
export interface PresetTarget {
  id: string;
  nodeType: string;
  memberId?: string;
  fieldValues: Record<string, unknown>;
}

/**
 * Which block member a canvas node is. Placed blocks record it; pipelines that
 * were ANNOTATED with block provenance after the fact do not, so fall back to
 * the member with the same node type — unambiguous whenever the block uses each
 * node type once, which every shipped block does.
 */
export function resolveMemberId(target: PresetTarget, block: Block): string | undefined {
  if (target.memberId && block.members.some((m) => m.memberId === target.memberId)) {
    return target.memberId;
  }
  const same = block.members.filter((m) => m.nodeType === target.nodeType);
  return same.length === 1 ? same[0].memberId : undefined;
}

function withoutWiring(config: Record<string, unknown>): Record<string, unknown> {
  return Object.fromEntries(Object.entries(config).filter(([, v]) => !isWiring(v)));
}

export interface PlannedUpdate {
  id: string;
  fieldValues: Record<string, unknown>;
  /** Set when a node preset was applied, so the node's own preset chip shows it. */
  sourcePreset?: { presetId: string; version: string | null; origin: PresetOrigin };
}

export async function planBlockPreset(
  block: Block,
  preset: BlockPreset,
  targets: readonly PresetTarget[],
  fetchNodePreset: FetchNodePreset
): Promise<PlannedUpdate[]> {
  const updates: PlannedUpdate[] = [];
  for (const target of targets) {
    const memberId = resolveMemberId(target, block);
    const entry: BlockPresetMember | undefined = memberId ? preset.members[memberId] : undefined;
    if (!entry) continue; // a preset that does not mention a member leaves it alone

    const current = target.fieldValues;
    const wiring = Object.fromEntries(Object.entries(current).filter(([, v]) => isWiring(v)));
    let next: Record<string, unknown> = current;
    let sourcePreset: PlannedUpdate['sourcePreset'];

    if (entry.nodePreset) {
      const np = await fetchNodePreset(target.nodeType, entry.nodePreset);
      next = applyPresetConfiguration(
        { partial: np.partial, configuration: withoutWiring(np.configuration) },
        next
      );
      sourcePreset = { presetId: np.presetId, version: np.version, origin: np.origin };
    }
    if (Object.keys(entry.configuration ?? {}).length > 0) {
      next = applyPresetConfiguration({ partial: true, configuration: entry.configuration }, next);
    }
    // Wiring always survives, including a wholesale (non-partial) node preset.
    updates.push({ id: target.id, fieldValues: { ...next, ...wiring }, sourcePreset });
  }
  return updates;
}

/**
 * The current settings of a placed block as a block preset — the "save these
 * settings" direction.
 *
 * A member that has a node preset applied REFERENCES it and overlays only the
 * fields that now differ from it, so the block preset does not duplicate what
 * the node preset already says. A member without one records its settings
 * directly. Wiring is left out either way.
 */
export async function presetFromCurrent(
  block: Block,
  meta: { presetId: string; name: string; description?: string },
  targets: readonly (PresetTarget & { sourcePreset?: NodePresetRef | null })[],
  fetchNodePreset: FetchNodePreset
): Promise<BlockPreset> {
  const members: Record<string, BlockPresetMember> = {};
  for (const target of targets) {
    const memberId = resolveMemberId(target, block);
    if (!memberId) continue;
    const settings = withoutWiring(target.fieldValues);
    delete settings.label; // the display name is the node's, not a setting
    if (target.sourcePreset) {
      const np = await fetchNodePreset(target.nodeType, target.sourcePreset);
      const base = np.configuration;
      const differs = Object.fromEntries(
        Object.entries(settings).filter(([k, v]) => JSON.stringify(base[k]) !== JSON.stringify(v))
      );
      members[memberId] = { nodePreset: target.sourcePreset, configuration: differs };
    } else {
      members[memberId] = { configuration: settings };
    }
  }
  return { presetId: meta.presetId, name: meta.name, description: meta.description ?? '', members };
}

/** Key-order-independent JSON, so `{a,b}` and `{b,a}` compare equal. */
function canonical(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonical).join(',')}]`;
  if (value && typeof value === 'object') {
    const o = value as Record<string, unknown>;
    return `{${Object.keys(o)
      .filter((k) => o[k] !== undefined)
      .sort()
      .map((k) => `${JSON.stringify(k)}:${canonical(o[k])}`)
      .join(',')}}`;
  }
  return JSON.stringify(value ?? null);
}

/**
 * Whether a block preset still describes the members: applying it again would
 * change nothing. `updates` is `planBlockPreset` run against `targets` as they are
 * now. A member edited by hand after the preset was applied makes this false —
 * which is how the chip knows to say "edited" without storing a snapshot.
 */
export function presetStillHolds(
  updates: readonly PlannedUpdate[],
  targets: readonly PresetTarget[]
): boolean {
  const byId = new Map(targets.map((t) => [t.id, t.fieldValues]));
  return updates.every((u) => canonical(u.fieldValues) === canonical(byId.get(u.id) ?? {}));
}
