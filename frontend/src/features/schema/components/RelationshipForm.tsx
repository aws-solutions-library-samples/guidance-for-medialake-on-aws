/**
 * The relationship rules on a relationship block's draft.
 *
 * Exactly the contract the record model carries (`RelationshipSpec`, wire shape in
 * `block_versions._relationship_wire`), which the Entity Service enforces at link time:
 *
 * * `sourceTypes` / `targetTypes`: the entity types each side may be;
 * * `cardinality`: `one_to_one`, `one_to_many`, `many_to_one` or `many_to_many`;
 * * `reverseLabel`: how the link reads from the target's side;
 * * `allowCircular`: whether an entity may link to itself;
 * * `hierarchy`: the target is the source's parent (a tree, not a graph);
 * * `endpointConstraints`: per side (`source`, `target`), an optional entity type and the
 *   closed list of values given fields must hold (`identityKind: human_person`);
 * * `endpointPairs`: the legal `(source, target)` pairings and the edge values each one sets.
 *   Empty keeps every source × target pairing.
 *
 * A draft may be incomplete; publish refuses missing endpoints or reverse label
 * (`SCHEMA-023`). The checks shown here are the same ones, so the person sees them first.
 */

import { Plus, Trash2 } from 'lucide-react';

import { useI18n } from '@/i18n';
import {
  Button,
  Input,
  Select,
  SelectItem,
  Switch,
  TextArea,
  ignoreCleared,
} from '@/shared/components/ui/primitives';

import { parseList } from '../domain';
import { CARDINALITIES, type EndpointConstraint, type RelationshipSpec } from '../types';
import { relationshipProblems } from './relationship-rules';

interface RelationshipFormProps {
  value: RelationshipSpec;
  onChange: (next: RelationshipSpec) => void;
  isDisabled?: boolean;
}

/** `field: value, value` per line, as the person types it. */
function constraintText(constraint: EndpointConstraint | undefined): string {
  return Object.entries(constraint?.fields ?? {})
    .map(([field, values]) => `${field}: ${values.join(', ')}`)
    .join('\n');
}

function parseConstraint(text: string): Record<string, string[]> {
  const fields: Record<string, string[]> = {};
  for (const line of text.split('\n')) {
    const [field, rest = ''] = line.split(':');
    const name = field?.trim();
    if (!name) continue;
    fields[name] = rest
      .split(',')
      .map((value) => value.trim())
      .filter(Boolean);
  }
  return fields;
}

function edgeValuesText(values: Record<string, string>): string {
  return Object.entries(values)
    .map(([key, value]) => `${key}=${value}`)
    .join(', ');
}

function parseEdgeValues(text: string): Record<string, string> {
  const out: Record<string, string> = {};
  for (const part of text.split(',')) {
    const [key, value] = part.split('=');
    if (key?.trim() && value?.trim()) out[key.trim()] = value.trim();
  }
  return out;
}

export function RelationshipForm({ value, onChange, isDisabled = false }: RelationshipFormProps) {
  const { t } = useI18n(['schema', 'common']);
  const set = (patch: Partial<RelationshipSpec>) => onChange({ ...value, ...patch });
  const problems = relationshipProblems(value);

  const setConstraint = (side: 'source' | 'target', patch: Partial<EndpointConstraint>) => {
    const current = value.endpointConstraints[side] ?? { entityTypeId: null, fields: {} };
    const next = { ...current, ...patch };
    const constraints = { ...value.endpointConstraints };
    if (!next.entityTypeId && Object.keys(next.fields).length === 0) delete constraints[side];
    else constraints[side] = next;
    set({ endpointConstraints: constraints });
  };

  const cardinalityItems = CARDINALITIES.map((id) => ({
    id,
    label: t(`RELATIONSHIP.CARDINALITY_${id.toUpperCase()}`),
  }));
  const typeItems = (types: string[]) => types.map((id) => ({ id, label: id }));

  return (
    <fieldset
      className="space-y-4 rounded-lg border border-border p-3"
      aria-describedby="relationship-hint"
    >
      <legend className="px-1 text-sm font-medium text-text">{t('RELATIONSHIP.TITLE')}</legend>
      <p id="relationship-hint" className="text-xs text-text-secondary">
        {t('RELATIONSHIP.HINT')}
      </p>

      <div className="grid grid-cols-2 gap-3">
        <Input
          label={t('RELATIONSHIP.SOURCE_TYPES')}
          placeholder={t('RELATIONSHIP.TYPES_PLACEHOLDER')}
          value={value.sourceTypes.join(', ')}
          isDisabled={isDisabled}
          onChange={(text) => set({ sourceTypes: parseList(text) })}
        />
        <Input
          label={t('RELATIONSHIP.TARGET_TYPES')}
          placeholder={t('RELATIONSHIP.TYPES_PLACEHOLDER')}
          value={value.targetTypes.join(', ')}
          isDisabled={isDisabled}
          onChange={(text) => set({ targetTypes: parseList(text) })}
        />
        <Select
          label={t('RELATIONSHIP.CARDINALITY')}
          items={cardinalityItems}
          selectedKey={value.cardinality}
          isDisabled={isDisabled}
          onSelectionChange={ignoreCleared((key) => set({ cardinality: String(key) }))}
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>
        <Input
          label={t('RELATIONSHIP.REVERSE_LABEL')}
          placeholder={t('RELATIONSHIP.REVERSE_LABEL_PLACEHOLDER')}
          value={value.reverseLabel}
          isDisabled={isDisabled}
          onChange={(reverseLabel) => set({ reverseLabel })}
        />
      </div>

      <div className="flex flex-wrap gap-6">
        <Switch
          isSelected={value.allowCircular}
          isDisabled={isDisabled}
          onChange={(allowCircular) => set({ allowCircular })}
        >
          {t('RELATIONSHIP.ALLOW_CIRCULAR')}
        </Switch>
        <Switch
          isSelected={value.hierarchy}
          isDisabled={isDisabled}
          onChange={(hierarchy) => set({ hierarchy })}
        >
          {t('RELATIONSHIP.HIERARCHY')}
        </Switch>
      </div>
      <p className="text-xs text-text-secondary">{t('RELATIONSHIP.TIGHTEN_HINT')}</p>

      <div className="grid grid-cols-2 gap-3">
        {(['source', 'target'] as const).map((side) => {
          const constraint = value.endpointConstraints[side];
          const sideTypes = side === 'source' ? value.sourceTypes : value.targetTypes;
          return (
            <div key={side} className="space-y-2">
              <p className="text-sm font-medium text-text">
                {t(`RELATIONSHIP.CONSTRAINT_${side.toUpperCase()}`)}
              </p>
              <Select
                label={t('RELATIONSHIP.CONSTRAINT_TYPE')}
                items={typeItems(sideTypes)}
                selectedKey={constraint?.entityTypeId ?? null}
                isDisabled={isDisabled}
                placeholder={t('RELATIONSHIP.CONSTRAINT_ANY_TYPE')}
                clearAction={{ label: t('RELATIONSHIP.CONSTRAINT_ANY_TYPE') }}
                onSelectionChange={(key) =>
                  setConstraint(side, { entityTypeId: key === null ? null : String(key) })
                }
              >
                {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
              </Select>
              <TextArea
                label={t('RELATIONSHIP.CONSTRAINT_FIELDS')}
                placeholder={t('RELATIONSHIP.CONSTRAINT_FIELDS_PLACEHOLDER')}
                value={constraintText(constraint)}
                isDisabled={isDisabled}
                onChange={(text: string) => setConstraint(side, { fields: parseConstraint(text) })}
              />
            </div>
          );
        })}
      </div>

      <section aria-label={t('RELATIONSHIP.PAIRS')} className="space-y-2">
        <div className="flex items-center justify-between">
          <p className="text-sm font-medium text-text">{t('RELATIONSHIP.PAIRS')}</p>
          {!isDisabled && (
            <Button
              variant="ghost"
              size="sm"
              onPress={() =>
                set({
                  endpointPairs: [
                    ...value.endpointPairs,
                    {
                      source: value.sourceTypes[0] ?? '',
                      target: value.targetTypes[0] ?? '',
                      edgeValues: {},
                    },
                  ],
                })
              }
            >
              <Plus className="mr-1 h-4 w-4" aria-hidden="true" />
              {t('RELATIONSHIP.ADD_PAIR')}
            </Button>
          )}
        </div>
        <p className="text-xs text-text-secondary">{t('RELATIONSHIP.PAIRS_HINT')}</p>
        <ul className="space-y-2">
          {value.endpointPairs.map((pair, index) => {
            const replace = (patch: Partial<typeof pair>) =>
              set({
                endpointPairs: value.endpointPairs.map((p, i) =>
                  i === index ? { ...p, ...patch } : p
                ),
              });
            return (
              <li
                // Pairs have no id; their position is their identity while editing.
                key={index}
                className="grid grid-cols-[1fr_1fr_1.4fr_auto] items-end gap-2"
              >
                <Select
                  label={t('RELATIONSHIP.PAIR_SOURCE')}
                  items={typeItems(value.sourceTypes)}
                  selectedKey={pair.source || null}
                  isDisabled={isDisabled}
                  onSelectionChange={ignoreCleared((key) => replace({ source: String(key) }))}
                >
                  {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
                </Select>
                <Select
                  label={t('RELATIONSHIP.PAIR_TARGET')}
                  items={typeItems(value.targetTypes)}
                  selectedKey={pair.target || null}
                  isDisabled={isDisabled}
                  onSelectionChange={ignoreCleared((key) => replace({ target: String(key) }))}
                >
                  {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
                </Select>
                <Input
                  label={t('RELATIONSHIP.PAIR_EDGE_VALUES')}
                  placeholder={t('RELATIONSHIP.PAIR_EDGE_VALUES_PLACEHOLDER')}
                  value={edgeValuesText(pair.edgeValues)}
                  isDisabled={isDisabled}
                  onChange={(text) => replace({ edgeValues: parseEdgeValues(text) })}
                />
                {!isDisabled && (
                  <Button
                    variant="ghost"
                    size="sm"
                    aria-label={t('RELATIONSHIP.REMOVE_PAIR', {
                      source: pair.source,
                      target: pair.target,
                    })}
                    onPress={() =>
                      set({ endpointPairs: value.endpointPairs.filter((_, i) => i !== index) })
                    }
                  >
                    <Trash2 className="h-4 w-4" aria-hidden="true" />
                  </Button>
                )}
              </li>
            );
          })}
        </ul>
      </section>

      {problems.length > 0 && (
        <ul className="space-y-1" aria-label={t('RELATIONSHIP.PROBLEMS')}>
          {problems.map((problem) => (
            <li key={problem.key + (problem.values ?? '')} className="text-xs text-warning">
              {t(`RELATIONSHIP.PROBLEM_${problem.key}`, { values: problem.values ?? '' })}
            </li>
          ))}
        </ul>
      )}
    </fieldset>
  );
}
