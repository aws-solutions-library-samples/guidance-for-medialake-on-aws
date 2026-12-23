/**
 * ParameterForm — the Parameters tab's body: Required, then the
 * declared sections, then Other options, each parameter a box or a fixed fact.
 *
 * It has no canvas dependency: the caller passes the values, the change callbacks and a
 * context. `ParametersTab` renders it for a canvas step; the preset editor will render it
 * with `context="preset"` (P1.8), which hides pins and the reference checks.
 *
 * The open groups are controlled by the caller, so a failed Save can open the group of
 * the first invalid field before focusing it.
 */

import type { Key } from 'react-aria-components';
import { Accordion } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { parameterDefaults, type NodeFieldDescriptor, type NodeSection } from '../../api/nodeTypes';
import { isFaceField } from '../../utils/faceFields';
import { manifestAwareT } from '../../utils/manifestText';
import type { ReferenceFinding } from '../../utils/referenceStatus';
import type { FieldControlHandle } from '../FieldControl';
import { DerivedLine, RewireNote } from './DerivedLine';
import { FixedFactBox } from './FixedFactBox';
import type { RewireNote as RewireNoteData } from './rewire';
import { OptionGroup } from './OptionGroup';
import { ParameterBox, type ParameterBoxContext } from './ParameterBox';
import { changedFromDefault } from './panelDraft';
import { conditionFields, formatValue, readableValue, sourceOf, tryCondition } from './panelText';
import { useApiOptionLabels } from '../fields/useApiFieldOptions';
import {
  OTHER_GROUP,
  REQUIRED_GROUP,
  assignTiers,
  type Placement,
  type TierResult,
} from './parameterTiers';

export interface ParameterFormProps {
  /** The version's form parameters (wired ones already dropped). */
  parameters: readonly NodeFieldDescriptor[];
  sections?: readonly NodeSection[];
  values: Record<string, unknown>;
  /** The pin overrides; omit to hide pins. */
  pins?: Record<string, boolean>;
  onChange: (name: string, value: unknown) => void;
  onUseDefault: (name: string) => void;
  onTogglePin?: (name: string) => void;
  /** Errors by parameter name. */
  errors?: Record<string, string>;
  /** The classified references of a parameter's value. */
  findingsFor?: (name: string) => readonly ReferenceFinding[];
  /** Parameters fixed by something outside the draft (a model capability), with the words. */
  externalFacts?: ReadonlyMap<string, string>;
  context: ParameterBoxContext;
  /** The open groups. */
  expanded: ReadonlySet<Key>;
  onExpandedChange: (keys: Set<Key>) => void;
  /** Receives each control's handle under its parameter name, for error jumps. */
  registerControl?: (name: string, handle: FieldControlHandle | null) => void;
  /** Focus a parameter (opening its group): the jump of "Change <field>". */
  focusParameter: (name: string) => void;
  /** Tiers computed by the caller, to share them with tab indicators; computed here if absent. */
  tiers?: TierResult;
  disabled?: boolean;
  /** Links the draft would remove, by the parameter that causes it (canvas context). */
  rewire?: readonly RewireNoteData[];
  /** The values the panel opened with, for "Keep <previous>". */
  baseline?: Record<string, unknown>;
  /** Open Docs › Outputs, from a derived line. */
  onSeeOutputs?: () => void;
  /** The value an external fact shows, when it is not the parameter's own value. */
  factValue?: (name: string) => string | undefined;
  /**
   * `canvas` (default): `values` is a step's complete configuration. `preset`: `values`
   * holds only the keys a preset sets. An absent key shows the node default greyed and
   * is not "Changed"; a set key is "Changed" and Use default removes it; keys the
   * version does not describe are listed under Other options as read-only facts, and
   * pins and reference checks are the caller's to leave out.
   */
  surface?: 'canvas' | 'preset';
}

export function ParameterForm({
  parameters,
  sections,
  values: valuesProp,
  pins,
  onChange,
  onUseDefault,
  onTogglePin,
  errors = {},
  findingsFor = () => [],
  externalFacts,
  context,
  expanded,
  onExpandedChange,
  registerControl,
  focusParameter,
  tiers,
  disabled,
  rewire = [],
  baseline = {},
  onSeeOutputs,
  factValue,
  surface = 'canvas',
}: ParameterFormProps) {
  const { t: rawT } = useI18n('workflows');
  const t = manifestAwareT(rawT);
  const isPreset = surface === 'preset';
  const byName = new Map(parameters.map((p) => [p.name, p]));
  // What the boxes show: in a preset, the node defaults under the keys it sets.
  const setKeys = valuesProp;
  const values = isPreset ? { ...parameterDefaults(parameters), ...setKeys } : valuesProp;
  const unknownKeys = isPreset ? Object.keys(setKeys).filter((k) => !byName.has(k)) : [];
  const { placements, groups } =
    tiers ?? assignTiers(parameters, values, { sections, externalFacts });
  // Names for ids an API-loaded list holds (connectors), for the group summaries.
  const optionLabels = useApiOptionLabels(parameters.map((p) => sourceOf(p)).filter(Boolean));
  const readable = (name: string) =>
    readableValue(byName.get(name)!, values[name], rawT, {
      stepLabel: context.stepLabel,
      optionLabels,
    });

  // The fact lines a box carries: derived values shown under it, then rewire warnings.
  const factsFor = (name: string) => {
    const lines = [];
    for (const [derivedName, placement] of placements) {
      if (placement.kind !== 'derived' || placement.shownUnder !== name) continue;
      const derived = byName.get(derivedName);
      if (!derived) continue;
      lines.push(
        <DerivedLine
          key={`d-${derivedName}`}
          field={t(derived.label)}
          value={formatValue(derived, placement.value, rawT)}
          reason={t(placement.reason)}
          onSeeOutputs={onSeeOutputs}
        />
      );
    }
    for (const note of rewire) {
      // A derived parameter has no box: its note goes on the box it is shown under,
      // whose change is what the person made.
      const placed = placements.get(note.field);
      const target = placed?.kind === 'derived' ? placed.shownUnder : note.field;
      if (target !== name) continue;
      const param = byName.get(name)!;
      lines.push(
        <RewireNote
          key={`r-${name}`}
          field={t(param.label)}
          value={formatValue(param, values[name], rawT)}
          from={note.from.map((port) => t(port))}
          to={note.to.map((port) => t(port))}
          steps={note.steps}
          previous={formatValue(param, baseline[name], rawT)}
          onKeep={() => onChange(name, baseline[name])}
        />
      );
    }
    return lines;
  };

  const title = (id: string, sectionTitle: string | null) =>
    id === REQUIRED_GROUP
      ? rawT('NODE_PANEL.GROUP.REQUIRED')
      : id === OTHER_GROUP
        ? rawT('NODE_PANEL.GROUP.OTHER')
        : t(sectionTitle ?? id);

  // What a box's fact lines depend on, as text: the memoized box compares this.
  const factsKeyFor = (name: string) =>
    JSON.stringify([
      [...placements].filter(([, p]) => p.kind === 'derived' && p.shownUnder === name),
      rewire.filter((note) => {
        const placed = placements.get(note.field);
        return (placed?.kind === 'derived' ? placed.shownUnder : note.field) === name;
      }),
      baseline[name] ?? null,
    ]);

  const renderOne = (name: string, placement: Placement) => {
    const param = byName.get(name)!;
    if (placement.kind === 'fact') {
      const decider = conditionFields(tryCondition(param.appliesWhen) ?? { all: [] })[0];
      const deciderParam = decider ? byName.get(decider) : undefined;
      return (
        <FixedFactBox
          key={name}
          name={name}
          label={t(param.label)}
          value={
            placement.source === 'applies_when'
              ? rawT('NODE_PANEL.FIELD.NOT_USED')
              : (factValue?.(name) ?? formatValue(param, values[name], rawT))
          }
          reason={placement.reason ? t(placement.reason) : null}
          change={
            deciderParam
              ? { field: t(deciderParam.label), onPress: () => focusParameter(deciderParam.name) }
              : undefined
          }
        />
      );
    }
    if (placement.kind !== 'required' && placement.kind !== 'optional') return null;
    const pinnable = pins !== undefined && param.type !== 'group' && param.type !== 'conditional';
    const facts = factsFor(name);
    return (
      <ParameterBox
        key={name}
        param={param}
        parameters={parameters}
        value={values[name]}
        values={values}
        placement={placement}
        error={errors[name]}
        findings={findingsFor(name)}
        pinned={pinnable ? isFaceField(param, pins) : undefined}
        onTogglePin={pinnable && onTogglePin ? () => onTogglePin(name) : undefined}
        onChange={(value) => onChange(name, value)}
        onSetField={onChange}
        onUseDefault={() => onUseDefault(name)}
        controlRef={registerControl ? (handle) => registerControl(name, handle) : undefined}
        context={context}
        facts={facts}
        factsKey={factsKeyFor(name)}
        {...(isPreset
          ? {
              changed: Object.prototype.hasOwnProperty.call(setKeys, name),
              inherited: !Object.prototype.hasOwnProperty.call(setKeys, name),
            }
          : {})}
        disabled={disabled}
      />
    );
  };

  const rendered = [
    ...groups,
    ...(unknownKeys.length > 0 && !groups.some((g) => g.id === OTHER_GROUP)
      ? [{ id: OTHER_GROUP, title: null, names: [] as string[] }]
      : []),
  ]
    .map((group) => {
      const shown = group.names.filter((n) => placements.get(n)?.kind !== 'hidden');
      const extra = group.id === OTHER_GROUP ? unknownKeys : [];
      if (shown.length === 0 && extra.length === 0) return null;
      const missing = shown.filter((n) => {
        const p = placements.get(n);
        return p?.kind === 'required' && !p.satisfied;
      }).length;
      const hasError = shown.some(
        (n) => !!errors[n] || findingsFor(n).some((f) => f.severity === 'error')
      );
      const facts = shown.filter((n) => placements.get(n)?.kind === 'fact');
      const changed = isPreset
        ? shown.filter((n) => Object.prototype.hasOwnProperty.call(setKeys, n))
        : changedFromDefault(
            Object.fromEntries(shown.map((n) => [n, values[n]])),
            shown.map((n) => byName.get(n)!)
          );
      const firstFact =
        shown.length > 0 && facts.length === shown.length ? placements.get(facts[0]!) : undefined;
      const summary =
        firstFact?.kind === 'fact' && firstFact.reason
          ? rawT('NODE_PANEL.GROUP.NOTHING_TO_SET', { reason: t(firstFact.reason) })
          : changed.length > 0
            ? rawT('NODE_PANEL.GROUP.CHANGED_SUMMARY', {
                fields: changed
                  .map((n) => `${t(byName.get(n)!.label)}: ${readable(n)}`)
                  .join(' · '),
              })
            : undefined;
      const fields = (
        <>
          {shown.map((n) => renderOne(n, placements.get(n)!))}
          {/* Keys this version does not describe: kept as they are, not editable here. */}
          {extra.map((key) => (
            <FixedFactBox
              key={`unknown-${key}`}
              name={key}
              kind="fixed-lock"
              label={key}
              value={JSON.stringify(setKeys[key])}
              reason={rawT('NODE_PANEL.FIELD.UNKNOWN_KEY')}
            />
          ))}
        </>
      );
      return {
        id: group.id,
        fields,
        card: (
          <OptionGroup
            key={group.id}
            id={group.id}
            title={title(group.id, group.title)}
            summary={summary}
            missing={missing}
            hasError={hasError}
          >
            {fields}
          </OptionGroup>
        ),
      };
    })
    .filter((g): g is NonNullable<typeof g> => g !== null);

  // One group is not a choice between groups: its fields stand on their own, with no
  // card to open first (an "Other options" card alone hid every field of most nodes).
  if (rendered.length === 1) {
    return <div className="flex flex-col gap-1.5">{rendered[0]!.fields}</div>;
  }
  return (
    <Accordion
      variant="card"
      allowsMultipleExpanded
      expandedKeys={expanded}
      onExpandedChange={onExpandedChange}
    >
      {rendered.map((g) => g.card)}
    </Accordion>
  );
}
