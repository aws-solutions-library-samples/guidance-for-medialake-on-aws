/**
 * Pure helpers over the rule document (schemaVersion 1).
 *
 * The document is Search's: `target`, and a `match` tree of `and` / `or` groups, `not`
 * wrappers and leaf clauses (`field` + `op` of `in`, `range` or `exists`). The editor works on
 * it immutably and addresses a node by its path: the list of child indexes from the root
 * (`not` has one child, index 0). Search stays the validator; these helpers only keep the
 * editor from building what it already knows is rejected (empty values, over the limits)
 * and map Search's per-path messages back onto the nodes they name.
 */

import type {
  RuleClause,
  RuleDocument,
  RuleFieldCatalog,
  RuleFieldDef,
  RuleGroup,
  RuleLeaf,
  RuleLeafOp,
  RuleTarget,
} from '../types';

export type NodePath = readonly number[];

export const RULE_SCHEMA_VERSION = 1;

/** The limits Search enforces, used when the catalog has not loaded yet. */
export const DEFAULT_LIMITS = { maxDepth: 5, maxLeafClauses: 20 } as const;

/** Collections accepts at most this many rules per collection. */
export const MAX_RULES_PER_COLLECTION = 20;

export const isLeaf = (clause: RuleClause): clause is RuleLeaf => 'field' in clause;

export function emptyDocument(target: RuleTarget): RuleDocument {
  return { schemaVersion: RULE_SCHEMA_VERSION, target, match: { op: 'and', clauses: [] } };
}

// --- reading and rewriting the tree -------------------------------------------------------

export function childrenOf(clause: RuleClause): RuleClause[] {
  if (isLeaf(clause)) return [];
  return clause.op === 'not' ? [clause.clause] : clause.clauses;
}

export function getNode(root: RuleClause, path: NodePath): RuleClause | undefined {
  let node: RuleClause | undefined = root;
  for (const index of path) {
    node = node ? childrenOf(node)[index] : undefined;
  }
  return node;
}

function withChild(clause: RuleClause, index: number, child: RuleClause): RuleClause {
  if (isLeaf(clause)) return clause;
  if (clause.op === 'not') return { op: 'not', clause: child };
  return { ...clause, clauses: clause.clauses.map((c, i) => (i === index ? child : c)) };
}

/** A copy of `root` with the node at `path` replaced. */
export function replaceNode(root: RuleClause, path: NodePath, node: RuleClause): RuleClause {
  if (path.length === 0) return node;
  const [head, ...rest] = path;
  const child = childrenOf(root)[head];
  if (!child) return root;
  return withChild(root, head, replaceNode(child, rest, node));
}

/**
 * A copy of `root` without the node at `path`. Removing the only child of a `not` removes the
 * `not` too, since a `not` without a clause is not a document. The root is never removed: it
 * is emptied instead.
 */
export function removeNode(root: RuleClause, path: NodePath): RuleClause {
  if (path.length === 0) return root;
  const parentPath = path.slice(0, -1);
  const parent = getNode(root, parentPath);
  if (!parent || isLeaf(parent)) return root;
  if (parent.op === 'not') return removeNode(root, parentPath);
  const index = path[path.length - 1];
  return replaceNode(root, parentPath, {
    ...parent,
    clauses: parent.clauses.filter((_, i) => i !== index),
  });
}

/** A copy of `root` with `child` appended to the group at `groupPath`. */
export function appendClause(root: RuleClause, groupPath: NodePath, child: RuleClause): RuleClause {
  const group = getNode(root, groupPath);
  if (!group || isLeaf(group) || group.op === 'not') return root;
  return replaceNode(root, groupPath, { ...group, clauses: [...group.clauses, child] });
}

/** Wrap a node in `not`, or unwrap it when it already is one ("exclude" toggle). */
export function toggleNot(root: RuleClause, path: NodePath): RuleClause {
  const node = getNode(root, path);
  if (!node) return root;
  return replaceNode(root, path, node.op === 'not' ? node.clause : { op: 'not', clause: node });
}

export function countLeaves(clause: RuleClause): number {
  if (isLeaf(clause)) return 1;
  return childrenOf(clause).reduce((sum, child) => sum + countLeaves(child), 0);
}

/** Search counts every node on a path, root included: `and` > `not` > leaf is depth 3. */
export function depthOf(clause: RuleClause): number {
  return 1 + Math.max(0, ...childrenOf(clause).map(depthOf));
}

export function flattenLeaves(
  clause: RuleClause,
  path: NodePath = [],
  negated = false
): { path: NodePath; leaf: RuleLeaf; negated: boolean }[] {
  if (isLeaf(clause)) return [{ path, leaf: clause, negated }];
  if (clause.op === 'not') return flattenLeaves(clause.clause, [...path, 0], !negated);
  return clause.clauses.flatMap((child, i) => flattenLeaves(child, [...path, i], negated));
}

/** A condition with nothing to test yet (an `in` with no value, a range with no bound). */
export function isEmptyLeaf(leaf: RuleLeaf): boolean {
  if (leaf.op === 'in') return leaf.value.length === 0;
  if (leaf.op === 'range') {
    return [leaf.gt, leaf.gte, leaf.lt, leaf.lte].every((bound) => bound === undefined);
  }
  return false;
}

// --- fields and leaves ---------------------------------------------------------------------

const OPERATOR_ORDER: RuleLeafOp[] = ['in', 'range', 'exists'];

export function fieldById(
  catalog: RuleFieldCatalog | undefined,
  fieldId: string
): RuleFieldDef | undefined {
  return catalog?.fields.find((f) => f.fieldId === fieldId);
}

/** The operators the field accepts, in the order the editor offers them. */
export function operatorsFor(field: RuleFieldDef | undefined): RuleLeafOp[] {
  if (!field) return OPERATOR_ORDER;
  return OPERATOR_ORDER.filter((op) => field.operators.includes(op));
}

export function newLeaf(field: RuleFieldDef, op: RuleLeafOp = operatorsFor(field)[0]): RuleLeaf {
  if (op === 'exists') return { field: field.fieldId, op };
  if (op === 'range') return { field: field.fieldId, op };
  return { field: field.fieldId, op: 'in', value: [] };
}

/** A leaf for another field: keep the operator when the new field supports it. */
export function retargetLeaf(leaf: RuleLeaf, field: RuleFieldDef): RuleLeaf {
  return newLeaf(field, field.operators.includes(leaf.op) ? leaf.op : undefined);
}

/** Parse the comma-separated text of an `in` value for the field's type. */
export function parseInValues(
  text: string,
  type: RuleFieldDef['type'] | undefined
): (string | number | boolean)[] {
  const parts = text
    .split(',')
    .map((p) => p.trim())
    .filter(Boolean);
  if (type === 'integer') return parts.map(Number).filter((n) => Number.isInteger(n));
  if (type === 'boolean')
    return parts.filter((p) => p === 'true' || p === 'false').map((p) => p === 'true');
  return parts;
}

/** A range bound as the field's type wants it: numbers for numeric fields, text for dates. */
export function parseBound(
  text: string,
  type: RuleFieldDef['type'] | undefined
): string | number | undefined {
  const trimmed = text.trim();
  if (!trimmed) return undefined;
  if (type === 'integer' || type === 'float') {
    const n = Number(trimmed);
    return Number.isFinite(n) ? n : undefined;
  }
  return trimmed;
}

/** The i18n key (under `RULES.PROBLEM`) of what keeps a leaf from being saved, or null. */
export function leafProblem(leaf: RuleLeaf): string | null {
  if (leaf.op === 'in') return leaf.value.length === 0 ? 'NO_VALUES' : null;
  if (leaf.op === 'range') {
    const bounds = [leaf.gt, leaf.gte, leaf.lt, leaf.lte];
    return bounds.every((b) => b === undefined || b === '') ? 'NO_BOUNDS' : null;
  }
  return null;
}

export type DocumentProblem = 'EMPTY' | 'INCOMPLETE' | 'TOO_MANY_CLAUSES' | 'TOO_DEEP';

/** What stops the document from being previewed or saved, ahead of asking Search. */
export function documentProblem(
  document: RuleDocument,
  limits: { maxDepth: number; maxLeafClauses: number } = DEFAULT_LIMITS
): DocumentProblem | null {
  const leaves = flattenLeaves(document.match);
  if (leaves.length === 0) return 'EMPTY';
  if (leaves.length > limits.maxLeafClauses) return 'TOO_MANY_CLAUSES';
  if (depthOf(document.match) > limits.maxDepth) return 'TOO_DEEP';
  if (leaves.some(({ leaf }) => leafProblem(leaf))) return 'INCOMPLETE';
  return null;
}

/** Drop empty groups the user left behind, so Search never sees `clauses: []`. */
export function pruneEmptyGroups(clause: RuleClause, isRoot = true): RuleClause | null {
  if (isLeaf(clause)) return clause;
  if (clause.op === 'not') {
    const inner = pruneEmptyGroups(clause.clause, false);
    return inner ? { op: 'not', clause: inner } : null;
  }
  const clauses = clause.clauses
    .map((c) => pruneEmptyGroups(c, false))
    .filter((c): c is RuleClause => c !== null);
  if (clauses.length === 0 && !isRoot) return null;
  return { ...clause, clauses };
}

// --- Search's per-path messages ----------------------------------------------------------

export interface PathMessage {
  path: string;
  message: string;
}

export interface ViolationsByNode {
  /** Messages keyed by `nodeKey(path)`. */
  byNode: Map<string, string[]>;
  /** Messages that name no node (the document, its target, a size limit). */
  general: string[];
}

export const nodeKey = (path: NodePath): string => path.join('/');

const SEGMENT = /^\.(?:clauses\[(\d+)\]|(clause)\b)/;

/**
 * Search names a problem by a path such as `match.clauses[1].clause.value[0]`. Walk the leading
 * `clauses[i]` / `clause` segments to the node, and keep the rest (`value[0]`, `gte`) as the
 * part of that node the message is about.
 */
export function parseViolationPath(path: string): { node: number[]; rest: string } | null {
  if (path !== 'match' && !path.startsWith('match.') && !path.startsWith('match[')) return null;
  let remaining = path.slice('match'.length);
  const node: number[] = [];
  for (;;) {
    const m = SEGMENT.exec(remaining);
    if (!m) break;
    node.push(m[1] !== undefined ? Number(m[1]) : 0);
    remaining = remaining.slice(m[0].length);
  }
  return { node, rest: remaining.replace(/^\./, '') };
}

/** Group Search's violations (the API's `details.violations`) by the node they belong to. */
export function groupViolations(messages: PathMessage[]): ViolationsByNode {
  const byNode = new Map<string, string[]>();
  const general: string[] = [];
  for (const { path, message } of messages) {
    const parsed = parseViolationPath(path);
    if (!parsed) {
      general.push(message);
      continue;
    }
    const key = nodeKey(parsed.node);
    byNode.set(key, [...(byNode.get(key) ?? []), message]);
  }
  return { byNode, general };
}

/** The `{ path, message }` list carried by an API validation error, in either wire shape. */
export function violationsFromError(error: unknown): PathMessage[] {
  const e = error as {
    details?: { violations?: unknown };
    validationErrors?: { field?: string; message?: string }[];
    field?: string;
    message?: string;
  } | null;
  if (!e) return [];
  const out: PathMessage[] = [];
  const raw = e.details?.violations;
  if (Array.isArray(raw)) {
    for (const item of raw as { field?: unknown; message?: unknown }[]) {
      if (typeof item?.message === 'string') {
        out.push({ path: typeof item.field === 'string' ? item.field : '', message: item.message });
      }
    }
  }
  for (const item of e.validationErrors ?? []) {
    if (item.message) out.push({ path: item.field ?? '', message: item.message });
  }
  return out;
}

/** The top-level, non-negated `in` and `range` conditions, as the facet panel reads them. */
export function selectionFromDocument(document: RuleDocument) {
  const facetValues: Record<string, string[]> = {};
  const facetRanges: Record<string, { min?: string; max?: string }> = {};
  for (const clause of (document.match as RuleGroup).clauses ?? []) {
    if (!isLeaf(clause)) continue;
    if (clause.op === 'in') facetValues[clause.field] = clause.value.map(String);
    if (clause.op === 'range') {
      facetRanges[clause.field] = {
        min: clause.gte !== undefined ? String(clause.gte) : undefined,
        max: clause.lte !== undefined ? String(clause.lte) : undefined,
      };
    }
  }
  return { facetValues, facetRanges };
}
