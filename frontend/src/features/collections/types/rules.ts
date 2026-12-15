/**
 * Rule wire types (`collections/{id}/rules`).
 *
 * The document is owned and validated by Search and stored verbatim by Collections
 * (design: Rules). Leaf operators and the field catalog follow
 * `backend/src/search/domain/rule_document.py`; the row fields follow `rules.py: rule_view`.
 */

export type RuleState = 'pending' | 'backfilling' | 'ready' | 'failed' | 'deleting';

export type RuleTarget = 'asset' | 'entity';

export type RuleGroupOp = 'and' | 'or' | 'not';
export type RuleLeafOp = 'in' | 'range' | 'exists';
export type RuleRangeBound = 'gt' | 'gte' | 'lt' | 'lte';

export interface RuleInLeaf {
  field: string;
  op: 'in';
  value: (string | number | boolean)[];
}
export interface RuleRangeLeaf {
  field: string;
  op: 'range';
  gt?: string | number;
  gte?: string | number;
  lt?: string | number;
  lte?: string | number;
}
export interface RuleExistsLeaf {
  field: string;
  op: 'exists';
}
export type RuleLeaf = RuleInLeaf | RuleRangeLeaf | RuleExistsLeaf;

export interface RuleGroup {
  op: 'and' | 'or';
  clauses: RuleClause[];
}
export interface RuleNot {
  op: 'not';
  clause: RuleClause;
}
export type RuleClause = RuleLeaf | RuleGroup | RuleNot;

export interface RuleDocument {
  schemaVersion: number;
  target: RuleTarget;
  match: RuleClause;
}

export interface RuleBackfill {
  backfillId: string;
  hitCount: number;
  completedAt: string | null;
  inclusionCount?: number;
  drift?: number;
}

/** A rule job's progress, present while a backfill or a delete runs. */
export interface RuleProgress {
  job: string | null;
  processed: number;
  removed: number;
  kept: number;
}

export type DeleteRuleItems = 'keep' | 'remove';

export interface CollectionRule {
  ruleId: string;
  collectionId: string;
  name: string;
  document: RuleDocument;
  ruleVersion: number;
  state: RuleState;
  savedMatchId?: string | null;
  backfillId?: string | null;
  lastBackfill?: RuleBackfill | null;
  error?: string | null;
  /** Why Search failed the rule: a field it tests was removed, or another validation failure. */
  failureReason?: 'FIELD_REMOVED' | 'RULE_INVALID' | null;
  /** The removed field ids when `failureReason` is `FIELD_REMOVED`. */
  failedFields?: string[];
  progress?: RuleProgress;
  /** What a delete does to the items the rule included. */
  deleteItems?: DeleteRuleItems | null;
  createdAt: string;
  createdBy: string;
  updatedAt: string;
  updatedBy: string;
}

export interface CreateRuleInput {
  name?: string;
  document: RuleDocument;
}

export interface UpdateRuleInput {
  name?: string;
  document?: RuleDocument;
  expectedRuleVersion?: number;
}

export interface RulePreviewInput {
  document: RuleDocument;
}

export interface RulePreviewResult {
  target: string;
  /** Search's count of documents the rule matches now; nothing is stored. */
  count: number;
}

export type RuleFieldType = 'keyword' | 'integer' | 'float' | 'date' | 'boolean';

/** One field a rule may test (`GET /search/rule-fields`). */
export interface RuleFieldDef {
  fieldId: string;
  type: RuleFieldType;
  operators: RuleLeafOp[];
}

export interface RuleFieldCatalog {
  target: RuleTarget;
  schemaVersion: number;
  limits: { maxDepth: number; maxLeafClauses: number };
  fields: RuleFieldDef[];
}
