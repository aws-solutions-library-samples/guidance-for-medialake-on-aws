/**
 * RuleFilterBar: the controlled filter editor for a rule document.
 *
 * Value in, `onChange` out. It reads no search store and no URL state, so a rule being edited
 * never disturbs the search the user came from, and two bars on one page do not share state.
 * Its model is the backend rule document: an `and` / `or` group of conditions and nested
 * groups, each condition a catalog field with an operator (`in`, `range`, `exists`), and an
 * "exclude" toggle that wraps a condition or group in `not`.
 *
 * It is built from the shared filter chrome: `FilterBar` / `FilterField` lay out each
 * condition, and `AppliedFilterChips` answers "what does this rule say" in one line per
 * condition, each removable. The field list is the catalog Search returns for the target, so
 * the bar never offers a field Search would reject. Search's messages arrive per node path
 * and are shown under the condition they name.
 */

import { useState } from 'react';
import { Plus, Trash2 } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Input, Select, SelectItem, Switch } from '@/shared/components/ui/primitives';
import {
  AppliedFilterChips,
  FilterBar,
  FilterField,
  type AppliedFilterChip,
} from '@/shared/components/filters';
import type {
  RuleClause,
  RuleDocument,
  RuleFieldCatalog,
  RuleFieldDef,
  RuleGroup,
  RuleLeaf,
  RuleLeafOp,
} from '../types';
import {
  DEFAULT_LIMITS,
  appendClause,
  countLeaves,
  depthOf,
  fieldById,
  flattenLeaves,
  isEmptyLeaf,
  isLeaf,
  newLeaf,
  nodeKey,
  operatorsFor,
  parseBound,
  parseInValues,
  removeNode,
  replaceNode,
  retargetLeaf,
  toggleNot,
  type NodePath,
  type ViolationsByNode,
} from './document';
import { fieldLabel } from './fieldLabel';

export interface RuleFilterBarProps {
  value: RuleDocument;
  onChange: (next: RuleDocument) => void;
  /** The fields the target allows; the bar is inert until it has loaded. */
  catalog: RuleFieldCatalog | undefined;
  /** Search's messages for this document, by node. */
  errors?: ViolationsByNode;
  isDisabled?: boolean;
}

type T = (key: string, vars?: Record<string, unknown>) => string;

interface Ctx {
  root: RuleClause;
  catalog: RuleFieldCatalog;
  errors: ViolationsByNode | undefined;
  isDisabled: boolean;
  limits: { maxDepth: number; maxLeafClauses: number };
  update: (next: RuleClause) => void;
  t: T;
}

/** Strip the `not` wrappers off a node; the wrapper's path is where "exclude" acts. */
function unwrap(node: RuleClause, path: NodePath) {
  let current = node;
  let currentPath = path;
  const visited: NodePath[] = [path];
  while (current.op === 'not') {
    current = current.clause;
    currentPath = [...currentPath, 0];
    visited.push(currentPath);
  }
  return { node: current, path: currentPath, notPath: path, negated: visited.length > 1, visited };
}

function messagesAt(ctx: Ctx, paths: NodePath[]): string[] {
  return paths.flatMap((p) => ctx.errors?.byNode.get(nodeKey(p)) ?? []);
}

function leafSummary(leaf: RuleLeaf, negated: boolean, t: T): string {
  const field = fieldLabel(leaf.field, t);
  let text: string;
  if (leaf.op === 'in') text = t('RULES.CHIP.IN', { field, values: leaf.value.join(', ') });
  else if (leaf.op === 'exists') text = t('RULES.CHIP.EXISTS', { field });
  else {
    const from = leaf.gte ?? leaf.gt;
    const to = leaf.lte ?? leaf.lt;
    text =
      from !== undefined && to !== undefined
        ? t('RULES.CHIP.BETWEEN', { field, from, to })
        : from !== undefined
          ? t('RULES.CHIP.FROM', { field, from })
          : t('RULES.CHIP.TO', { field, to: to ?? '' });
  }
  return negated ? t('RULES.CHIP.NOT', { condition: text }) : text;
}

export function RuleFilterBar({
  value,
  onChange,
  catalog,
  errors,
  isDisabled = false,
}: RuleFilterBarProps) {
  const { t } = useI18n(['collections', 'common']);

  if (!catalog) {
    return (
      <p className="text-sm text-[var(--color-text-secondary)]" data-testid="rule-bar-loading">
        {t('RULES.FIELDS_LOADING')}
      </p>
    );
  }

  const ctx: Ctx = {
    root: value.match,
    catalog,
    errors,
    isDisabled,
    limits: catalog.limits ?? DEFAULT_LIMITS,
    update: (match) => onChange({ ...value, match }),
    t,
  };

  const chips: AppliedFilterChip[] = flattenLeaves(value.match)
    .filter(({ leaf }) => !isEmptyLeaf(leaf))
    .map(({ path, leaf, negated }) => ({
      id: `${nodeKey(path)}:${leaf.field}`,
      label: leafSummary(leaf, negated, t),
      onRemove: () => ctx.update(removeNode(value.match, path)),
    }));

  return (
    <div className="space-y-3" data-testid="rule-filter-bar">
      <AppliedFilterChips
        chips={isDisabled ? [] : chips}
        onClearAll={() => ctx.update({ op: 'and', clauses: [] })}
      />
      {isDisabled && chips.length > 0 && (
        <p className="text-xs text-[var(--color-text-secondary)]">
          {t('RULES.CONDITIONS_COUNT', { count: chips.length })}
        </p>
      )}
      <GroupEditor ctx={ctx} node={value.match as RuleGroup} path={[]} isRoot />
      {(errors?.general ?? []).map((message) => (
        <p key={message} role="alert" className="text-xs text-[var(--color-danger)]">
          {message}
        </p>
      ))}
    </div>
  );
}

// --- groups --------------------------------------------------------------------------------

function GroupEditor({
  ctx,
  node,
  path,
  isRoot = false,
  negated = false,
  notPath = path,
  messages = [],
}: {
  ctx: Ctx;
  node: RuleGroup;
  path: NodePath;
  isRoot?: boolean;
  negated?: boolean;
  notPath?: NodePath;
  messages?: string[];
}) {
  const { t, catalog } = ctx;
  const leafCount = countLeaves(ctx.root);
  const canAddLeaf = !ctx.isDisabled && leafCount < ctx.limits.maxLeafClauses;
  const firstField = catalog.fields[0];

  const tryAppend = (child: RuleClause): RuleClause | null => {
    const next = appendClause(ctx.root, path, child);
    return depthOf(next) > ctx.limits.maxDepth ? null : next;
  };

  const leaf = firstField ? newLeaf(firstField) : null;
  const addLeafTo = leaf ? tryAppend(leaf) : null;
  const addGroupTo = leaf ? tryAppend({ op: 'and', clauses: [leaf] }) : null;

  const options = [
    { id: 'and', label: t('RULES.MATCH_ALL') },
    { id: 'or', label: t('RULES.MATCH_ANY') },
  ];

  return (
    <div
      className="space-y-2 rounded-md border border-[var(--color-border)] p-3"
      data-testid={isRoot ? 'rule-root-group' : 'rule-group'}
      role="group"
      aria-label={t('RULES.GROUP')}
    >
      <div className="flex flex-wrap items-center gap-3">
        <Select
          aria-label={t('RULES.GROUP_OPERATOR')}
          selectedKey={node.op}
          onSelectionChange={(key) =>
            key && ctx.update(replaceNode(ctx.root, path, { ...node, op: key as 'and' | 'or' }))
          }
          items={options}
          isDisabled={ctx.isDisabled}
          className="w-48"
          data-testid="rule-group-op"
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>
        {!isRoot && (
          <>
            <Switch
              isSelected={negated}
              onChange={() => ctx.update(toggleNot(ctx.root, notPath))}
              isDisabled={ctx.isDisabled}
              data-testid="rule-group-not"
            >
              {t('RULES.EXCLUDE')}
            </Switch>
            <Button
              variant="ghost"
              size="sm"
              onPress={() => ctx.update(removeNode(ctx.root, notPath))}
              isDisabled={ctx.isDisabled}
              aria-label={t('RULES.REMOVE_GROUP')}
              data-testid="rule-group-remove"
            >
              <Trash2 className="h-4 w-4" />
            </Button>
          </>
        )}
      </div>

      {messages.map((m) => (
        <p key={m} role="alert" className="text-xs text-[var(--color-danger)]">
          {m}
        </p>
      ))}

      {node.clauses.length === 0 && (
        <p className="text-sm text-[var(--color-text-secondary)]">{t('RULES.GROUP_EMPTY')}</p>
      )}

      <div className="space-y-2">
        {node.clauses.map((child, i) => (
          <ClauseEditor key={i} ctx={ctx} node={child} path={[...path, i]} />
        ))}
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <Button
          variant="secondary"
          size="sm"
          onPress={() => addLeafTo && ctx.update(addLeafTo)}
          isDisabled={!canAddLeaf || !addLeafTo}
          data-testid="rule-add-condition"
        >
          <Plus className="mr-1 h-4 w-4" />
          {t('RULES.ADD_CONDITION')}
        </Button>
        <Button
          variant="ghost"
          size="sm"
          onPress={() => addGroupTo && ctx.update(addGroupTo)}
          isDisabled={!canAddLeaf || !addGroupTo}
          data-testid="rule-add-group"
        >
          {t('RULES.ADD_GROUP')}
        </Button>
        {(!canAddLeaf || !addGroupTo) && !ctx.isDisabled && firstField && (
          <span className="text-xs text-[var(--color-text-secondary)]">
            {t('RULES.LIMITS', {
              leaves: ctx.limits.maxLeafClauses,
              depth: ctx.limits.maxDepth,
            })}
          </span>
        )}
      </div>
    </div>
  );
}

function ClauseEditor({ ctx, node, path }: { ctx: Ctx; node: RuleClause; path: NodePath }) {
  const u = unwrap(node, path);
  const messages = messagesAt(ctx, u.visited);
  if (isLeaf(u.node)) {
    return (
      <LeafEditor
        ctx={ctx}
        leaf={u.node}
        path={u.path}
        negated={u.negated}
        notPath={u.notPath}
        messages={messages}
      />
    );
  }
  return (
    <GroupEditor
      ctx={ctx}
      node={u.node as RuleGroup}
      path={u.path}
      negated={u.negated}
      notPath={u.notPath}
      messages={messages}
    />
  );
}

// --- leaves --------------------------------------------------------------------------------

function LeafEditor({
  ctx,
  leaf,
  path,
  negated,
  notPath,
  messages,
}: {
  ctx: Ctx;
  leaf: RuleLeaf;
  path: NodePath;
  negated: boolean;
  notPath: NodePath;
  messages: string[];
}) {
  const { t, catalog } = ctx;
  const field = fieldById(catalog, leaf.field);
  const setLeaf = (next: RuleLeaf) => ctx.update(replaceNode(ctx.root, path, next));

  const fieldItems = catalog.fields.map((f) => ({
    id: f.fieldId,
    label: fieldLabel(f.fieldId, t),
  }));
  // A field the catalog no longer lists (an older rule) stays selectable so it is visible.
  if (!field) fieldItems.unshift({ id: leaf.field, label: fieldLabel(leaf.field, t) });
  const opItems = operatorsFor(field).map((op) => ({
    id: op,
    label: t(`RULES.OP.${op.toUpperCase()}`),
  }));

  return (
    <div className="space-y-1" data-testid="rule-condition">
      <FilterBar>
        <FilterField label={t('RULES.FIELD')} width="md">
          <Select
            aria-label={t('RULES.FIELD')}
            selectedKey={leaf.field}
            onSelectionChange={(key) => {
              const next = key ? fieldById(catalog, key) : undefined;
              if (next) setLeaf(retargetLeaf(leaf, next));
            }}
            items={fieldItems}
            isDisabled={ctx.isDisabled}
            data-testid="rule-leaf-field"
          >
            {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
          </Select>
        </FilterField>
        <FilterField label={t('RULES.CONDITION')} width="sm">
          <Select
            aria-label={t('RULES.CONDITION')}
            selectedKey={leaf.op}
            onSelectionChange={(key) => {
              if (key && field) setLeaf(newLeaf(field, key as RuleLeafOp));
            }}
            items={opItems}
            isDisabled={ctx.isDisabled || !field}
            data-testid="rule-leaf-op"
          >
            {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
          </Select>
        </FilterField>
        <FilterField label={t('RULES.VALUE')} width="grow">
          <LeafValue
            leaf={leaf}
            field={field}
            onChange={setLeaf}
            isDisabled={ctx.isDisabled}
            t={t}
          />
        </FilterField>
        <div className="flex items-center gap-2 pb-1">
          <Switch
            isSelected={negated}
            onChange={() => ctx.update(toggleNot(ctx.root, notPath))}
            isDisabled={ctx.isDisabled}
            data-testid="rule-leaf-not"
          >
            {t('RULES.EXCLUDE')}
          </Switch>
          <Button
            variant="ghost"
            size="sm"
            onPress={() => ctx.update(removeNode(ctx.root, notPath))}
            isDisabled={ctx.isDisabled}
            aria-label={t('RULES.REMOVE_CONDITION')}
            data-testid="rule-leaf-remove"
          >
            <Trash2 className="h-4 w-4" />
          </Button>
        </div>
      </FilterBar>
      {messages.map((m) => (
        <p key={m} role="alert" className="text-xs text-[var(--color-danger)]">
          {m}
        </p>
      ))}
    </div>
  );
}

function LeafValue({
  leaf,
  field,
  onChange,
  isDisabled,
  t,
}: {
  leaf: RuleLeaf;
  field: RuleFieldDef | undefined;
  onChange: (leaf: RuleLeaf) => void;
  isDisabled: boolean;
  t: T;
}) {
  if (leaf.op === 'exists') {
    return (
      <p className="py-2 text-sm text-[var(--color-text-secondary)]">{t('RULES.EXISTS_HINT')}</p>
    );
  }
  if (leaf.op === 'range') {
    const inputType =
      field?.type === 'date'
        ? 'date'
        : field?.type === 'float' || field?.type === 'integer'
          ? 'number'
          : 'text';
    const setBound = (key: 'gte' | 'lte', text: string) => {
      const next = { ...leaf };
      delete next[key];
      const parsed = parseBound(text, field?.type);
      onChange(parsed === undefined ? next : { ...next, [key]: parsed });
    };
    return (
      <div className="flex items-center gap-2">
        <Input
          aria-label={t('RULES.RANGE_FROM')}
          type={inputType}
          value={String(leaf.gte ?? leaf.gt ?? '')}
          onChange={(text) => setBound('gte', text)}
          isDisabled={isDisabled}
          data-testid="rule-range-from"
        />
        <span aria-hidden="true">–</span>
        <Input
          aria-label={t('RULES.RANGE_TO')}
          type={inputType}
          value={String(leaf.lte ?? leaf.lt ?? '')}
          onChange={(text) => setBound('lte', text)}
          isDisabled={isDisabled}
          data-testid="rule-range-to"
        />
      </div>
    );
  }
  return <InValues leaf={leaf} field={field} onChange={onChange} isDisabled={isDisabled} t={t} />;
}

/**
 * The comma-separated values of an `in` condition. The text is kept as typed while the user
 * edits (a trailing comma is not a value yet) and re-read from the document when something
 * else changes it, such as "start from current search".
 */
function InValues({
  leaf,
  field,
  onChange,
  isDisabled,
  t,
}: {
  leaf: Extract<RuleLeaf, { op: 'in' }>;
  field: RuleFieldDef | undefined;
  onChange: (leaf: RuleLeaf) => void;
  isDisabled: boolean;
  t: T;
}) {
  const external = leaf.value.join(', ');
  const [draft, setDraft] = useState(external);
  // The typed text wins while it still means what the document says; otherwise the document does.
  const shown = parseInValues(draft, field?.type).join(', ') === external ? draft : external;

  return (
    <Input
      aria-label={t('RULES.VALUE')}
      value={shown}
      placeholder={
        field?.type === 'boolean'
          ? t('RULES.VALUES_BOOLEAN_PLACEHOLDER')
          : t('RULES.VALUES_PLACEHOLDER')
      }
      onChange={(text) => {
        setDraft(text);
        onChange({ ...leaf, value: parseInValues(text, field?.type) });
      }}
      isDisabled={isDisabled}
      data-testid="rule-leaf-value"
    />
  );
}
