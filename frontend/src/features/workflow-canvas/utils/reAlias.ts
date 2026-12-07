/**
 * Alias rewriting for a subgraph that is about to be placed on a canvas.
 *
 * A node's alias is what other nodes' parameters name it by:
 * `{{nodes.<alias>.output.<path>}}`. Copy, paste, duplicate and dropping a block
 * all place a SUBGRAPH — several nodes plus the edges between them — and until
 * this module the subgraph kept its aliases. Two things went wrong:
 *
 *   - pasted onto the same canvas, the copy's aliases collided with the
 *     originals', so the copy's `collect` still read `{{nodes.align_submit…}}`
 *     and resolved to the ORIGINAL submit, silently — the pasted trio ran, but
 *     off someone else's job;
 *   - pasted onto another canvas, an alias that happened to exist there did the
 *     same thing.
 *
 * The rule: every alias in the placed set gets a name unique on the target
 * canvas, and every reference INSIDE the set to a renamed alias is rewritten to
 * follow it. References to aliases OUTSIDE the set are left exactly as they are —
 * a pasted node that reads `{{nodes.manual_trigger.output.asset_id}}` is
 * legitimately reading its upstream, and the paste is where the user reconnects
 * it if that is not what they meant.
 *
 * Pure: no store, no React. The same function serves the clipboard and blocks.
 */

import { generateAlias, ensureUniqueAlias } from '../services/pipelineSerializer';

/** The minimum a node needs to carry for aliasing. Matches `WorkflowNode.data`. */
export interface AliasedNodeData {
  label: string;
  alias?: string;
  fieldValues?: Record<string, unknown>;
  configuration?: Record<string, unknown>;
}

export interface AliasedNode {
  id: string;
  data: AliasedNodeData;
}

/** The alias a node is actually known by — authored, or derived from its label. */
export function effectiveAlias(data: AliasedNodeData): string {
  return data.alias || generateAlias(data.label);
}

/**
 * Rewrite every `{{nodes.<old>.…}}` reference in `value` according to `renames`.
 *
 * Walks strings, arrays and plain objects; leaves everything else untouched.
 * Whitespace inside the braces is preserved, so `{{ nodes.x.output.y }}` keeps
 * its spacing. Only a WHOLE alias matches: renaming `proxy` must not touch
 * `proxy_2`, which is why the pattern requires the following `.`.
 */
export function rewriteReferences<T>(value: T, renames: ReadonlyMap<string, string>): T {
  if (renames.size === 0) return value;
  if (typeof value === 'string') {
    return value.replace(
      /\{\{(\s*)nodes\.([A-Za-z0-9_-]+)\./g,
      (whole, space: string, alias: string) => {
        const renamed = renames.get(alias);
        return renamed ? `{{${space}nodes.${renamed}.` : whole;
      }
    ) as unknown as T;
  }
  if (Array.isArray(value)) {
    return value.map((v) => rewriteReferences(v, renames)) as unknown as T;
  }
  if (value !== null && typeof value === 'object') {
    const out: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(value as Record<string, unknown>)) {
      out[k] = rewriteReferences(v, renames);
    }
    return out as T;
  }
  return value;
}

/**
 * Give every node in `placed` an alias unique against `existingAliases`, and
 * rewrite the references between them to match.
 *
 * `existingAliases` is the TARGET canvas's aliases (excluding the placed set).
 * A placed node whose alias is already free keeps it — so a paste onto an empty
 * canvas is byte-identical to the copy, which is what "paste a block into a new
 * pipeline" should mean.
 */
export function reAlias<N extends AliasedNode>(
  placed: readonly N[],
  existingAliases: readonly string[]
): { nodes: N[]; renames: Map<string, string> } {
  const taken = [...existingAliases];
  const renames = new Map<string, string>();

  const renamed = placed.map((node) => {
    const current = effectiveAlias(node.data);
    const unique = ensureUniqueAlias(current, taken);
    taken.push(unique);
    if (unique !== current) renames.set(current, unique);
    // Always pin the alias explicitly. A node that had been relying on the label
    // fallback would otherwise change alias the next time its label was edited,
    // and every reference to it would break.
    return { ...node, data: { ...node.data, alias: unique } };
  });

  if (renames.size === 0) return { nodes: renamed, renames };

  const nodes = renamed.map((node) => ({
    ...node,
    data: {
      ...node.data,
      fieldValues: node.data.fieldValues
        ? rewriteReferences(node.data.fieldValues, renames)
        : node.data.fieldValues,
      configuration: node.data.configuration
        ? rewriteReferences(node.data.configuration, renames)
        : node.data.configuration,
    },
  }));

  return { nodes, renames };
}
