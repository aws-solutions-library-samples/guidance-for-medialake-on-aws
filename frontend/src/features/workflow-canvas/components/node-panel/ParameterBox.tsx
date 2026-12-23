/**
 * ParameterBox — one parameter of the node settings panel.
 *
 * The label row holds the label, the status chips (Must set, Pre-filled, Changed,
 * Error), the default with Use default when the value differs, and the pin. Under it
 * the control (FieldControl without its own label), one help line with More when the
 * description says more, and the fact lines that follow from the value.
 *
 * The box is not focusable. The control's `aria-describedby` lists the status words,
 * then the help line, then the facts.
 */

import { memo, useId, type ReactNode, type Ref } from 'react';
import { Pin } from 'lucide-react';
import {
  Button,
  FieldBox,
  StatusChip,
  ToggleButton,
  Tooltip,
} from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import type { NodeFieldDescriptor } from '../../api/nodeTypes';
import { manifestAwareT } from '../../utils/manifestText';
import { flattenWhitespace } from '../../utils/firstSentence';
import { HelpLine } from './HelpLine';
import { REFERENCE_PROBLEM_KEY, type ReferenceFinding } from '../../utils/referenceStatus';
import { FieldControl, type FieldControlHandle } from '../FieldControl';
import type { UpstreamNode } from '../ReferencePicker';
import { isDefaultValue, sameValue } from './panelDraft';
import type { Placement } from './parameterTiers';
import { formatValue, requiredWhenText } from './panelText';
import { ReferenceChip } from './ReferenceChip';

type BoxPlacement = Extract<Placement, { kind: 'required' } | { kind: 'optional' }>;

export interface ParameterBoxContext {
  ownInstanceId?: string;
  ownNodeType?: string;
  upstream?: UpstreamNode[];
  /** Variables the node fills itself; the prompt variables field never asks for them. */
  suppliedVariables?: string[];
  /** The display name of the step with an alias. */
  stepLabel: (alias: string) => string | undefined;
}

export interface ParameterBoxProps {
  param: NodeFieldDescriptor;
  /** Every parameter of the version, for the "Required when" sentence. */
  parameters: readonly NodeFieldDescriptor[];
  value: unknown;
  /** The draft's parameter values. */
  values: Record<string, unknown>;
  placement: BoxPlacement;
  /** A validation or server error for this parameter. */
  error?: string;
  /** The value's step references, classified. */
  findings?: readonly ReferenceFinding[];
  /** The pin state; `undefined` hides the pin (a preset, a wired-only parameter). */
  pinned?: boolean;
  onTogglePin?: () => void;
  onChange: (value: unknown) => void;
  onSetField: (name: string, value: unknown) => void;
  onUseDefault: () => void;
  controlRef?: Ref<FieldControlHandle>;
  context: ParameterBoxContext;
  /** Extra fact lines (derived values, port consequences). */
  facts?: ReactNode[];
  /** Changes whenever `facts` would render differently; the memo compares it instead of the elements. */
  factsKey?: string;
  disabled?: boolean;
  /**
   * Overrides "Changed". In the preset editor a parameter is changed when the preset
   * sets it, whatever its value; Use default then removes it.
   */
  changed?: boolean;
  /** The value shown is the node default, not one the preset sets: the control is greyed. */
  inherited?: boolean;
}

const TEXT_TYPES = new Set(['text', 'textarea']);

function ParameterBoxImpl({
  param,
  parameters,
  value,
  values,
  placement,
  error,
  findings = [],
  pinned,
  onTogglePin,
  onChange,
  onSetField,
  onUseDefault,
  controlRef,
  context,
  facts = [],
  disabled,
  changed: changedOverride,
  inherited,
}: ParameterBoxProps) {
  const { t: rawT } = useI18n('workflows');
  const t = manifestAwareT(rawT);
  const uid = useId();
  const labelId = `${uid}-label`;
  const statusId = `${uid}-status`;
  const helpId = `${uid}-help`;
  const factsId = `${uid}-facts`;

  const label = t(param.label);
  const required = placement.kind === 'required';
  const mustSet = required && placement.tier === 'must-set';
  const satisfied = required ? placement.satisfied : true;
  const hasDefault = param.default !== undefined && param.default !== null;
  const changed = changedOverride ?? (hasDefault ? !isDefaultValue(param, value) : false);
  const errorFindings = findings.filter((f) => f.severity === 'error');
  const warningFindings = findings.filter((f) => f.severity === 'warning');
  const findingText = (f: ReferenceFinding) =>
    rawT(`NODE_PANEL.REFERENCE.${REFERENCE_PROBLEM_KEY[f.problem]}`, {
      alias: f.alias,
      step: f.step,
    });
  const errorMessage = error ?? (errorFindings[0] ? findingText(errorFindings[0]) : undefined);

  // The help line: the manifest's `help`, else the whole description, on one line
  // while it fits (HelpLine measures the cut).
  const description = param.description ? flattenWhitespace(t(param.description)) : '';
  const helpText = param.help ? t(param.help) : description;
  const hasHelp = helpText.length > 0;

  const statusWords = [
    rawT(required ? 'NODE_PANEL.STATUS.REQUIRED' : 'NODE_PANEL.STATUS.OPTIONAL'),
    mustSet ? rawT('NODE_PANEL.CHIP.NO_DEFAULT') : null,
    changed ? rawT('NODE_PANEL.STATUS.CHANGED') : null,
    errorMessage ? rawT('NODE_PANEL.STATUS.ERROR', { message: errorMessage }) : null,
  ].filter(Boolean);

  const factLines: ReactNode[] = [
    ...errorFindings.slice(error ? 0 : 1).map((f) => (
      <span key={`e-${f.match}`} className="text-danger">
        {findingText(f)}
      </span>
    )),
    ...warningFindings.map((f) => <span key={`w-${f.match}`}>{findingText(f)}</span>),
    ...facts,
  ];

  const describedBy = [statusId, hasHelp ? helpId : null, factLines.length ? factsId : null]
    .filter(Boolean)
    .join(' ');

  const renderControl = (ref: Ref<FieldControlHandle> | undefined) => (
    <FieldControl
      field={param}
      value={value}
      onChange={onChange}
      onSetField={onSetField}
      // A pick that fills siblings: the panel's reducer applies each in turn.
      onSetFields={(updates) => {
        for (const [fieldName, next] of Object.entries(updates)) onSetField(fieldName, next);
      }}
      allValues={values}
      error={errorMessage}
      touched={!!errorMessage}
      disabled={disabled}
      ownInstanceId={context.ownInstanceId}
      ownNodeType={context.ownNodeType}
      upstream={context.upstream}
      suppliedVariables={context.suppliedVariables}
      t={rawT}
      renderLabel={false}
      describedBy={describedBy}
      controlRef={ref}
    />
  );

  // A yes/no field is one line: its checkbox sits before the label instead of on a row
  // of its own under it. The label text toggles it too.
  const inlineCheckbox = param.type === 'boolean';
  const labelRow = (
    <>
      {/* The status words the control is described by; in the label row so a yes/no
          field, which has no control row, leaves no empty slot. */}
      <span id={statusId} className="sr-only">
        {statusWords.join(', ')}
      </span>
      {inlineCheckbox && (
        <span className={inherited ? 'opacity-60 focus-within:opacity-100' : undefined}>
          {renderControl(controlRef)}
        </span>
      )}
      <span
        id={labelId}
        className={
          inlineCheckbox && !disabled
            ? 'cursor-pointer select-none text-sm font-medium text-[var(--color-text)]'
            : 'text-sm font-medium text-[var(--color-text)]'
        }
        onClick={inlineCheckbox && !disabled ? () => onChange(!value) : undefined}
      >
        {label}
      </span>
      {mustSet && (
        <StatusChip kind="must-set" satisfied={satisfied}>
          {rawT('NODE_PANEL.CHIP.MUST_SET')}
        </StatusChip>
      )}
      {required && !mustSet && (
        <StatusChip kind="pre-filled">{rawT('NODE_PANEL.CHIP.PRE_FILLED')}</StatusChip>
      )}
      {changed && <StatusChip kind="changed">{rawT('NODE_PANEL.CHIP.CHANGED')}</StatusChip>}
      {errorMessage && <StatusChip kind="error">{rawT('NODE_PANEL.CHIP.ERROR')}</StatusChip>}
      <span className="ml-auto flex items-center gap-2 text-xs text-[var(--color-text-secondary)]">
        {hasDefault && (
          <span>
            {rawT('NODE_PANEL.FIELD.DEFAULT', { value: formatValue(param, param.default, rawT) })}
          </span>
        )}
        {mustSet && <span>{rawT('NODE_PANEL.CHIP.NO_DEFAULT')}</span>}
        {changed && (hasDefault || changedOverride !== undefined) && !disabled && (
          <Button
            variant="ghost"
            size="sm"
            className="h-6 px-1.5 text-xs"
            aria-label={rawT('NODE_PANEL.FIELD.USE_DEFAULT_LABEL', { label })}
            onPress={onUseDefault}
          >
            {rawT('NODE_PANEL.FIELD.USE_DEFAULT')}
          </Button>
        )}
        {pinned !== undefined && onTogglePin && (
          <Tooltip content={rawT('NODE_PANEL.FIELD.PIN', { label })}>
            <ToggleButton
              size="sm"
              // A pinned field is a quiet tint, not a filled block: most boxes carry one.
              className={({ isSelected }) =>
                isSelected
                  ? 'h-7 w-7 justify-center border-[var(--color-primary)]/40 bg-[var(--color-primary)]/15 p-0 text-[var(--color-primary)]'
                  : 'h-7 w-7 justify-center p-0'
              }
              isSelected={pinned}
              onChange={onTogglePin}
              aria-label={rawT('NODE_PANEL.FIELD.PIN', { label })}
              isDisabled={disabled}
            >
              <Pin className="h-3.5 w-3.5" aria-hidden="true" />
            </ToggleButton>
          </Tooltip>
        )}
      </span>
    </>
  );

  return (
    <FieldBox
      data-param={param.name}
      aria-labelledby={labelId}
      role="group"
      status={errorMessage ? 'error' : required && !satisfied ? 'missing' : undefined}
      label={labelRow}
      help={
        hasHelp || (required && placement.conditional) || errorMessage ? (
          <span id={helpId} className="flex flex-col gap-0.5">
            {/* Visible here; announced once, through the status words. */}
            {errorMessage && (
              <span aria-hidden="true" className="text-danger">
                {errorMessage}
              </span>
            )}
            <HelpLine
              text={helpText}
              fullText={description || undefined}
              prefix={
                required && placement.conditional ? (
                  <span className="mr-1 font-medium">
                    {requiredWhenText(param.requiredWhen, parameters, rawT)}.
                  </span>
                ) : undefined
              }
              moreLabel={rawT('NODE_PANEL.FIELD.MORE_HELP')}
              lessLabel={rawT('NODE_PANEL.FIELD.LESS_HELP')}
            />
          </span>
        ) : undefined
      }
      facts={
        factLines.length
          ? [
              <span key="facts" id={factsId} className="flex flex-col gap-1">
                {factLines}
              </span>,
            ]
          : undefined
      }
    >
      {inlineCheckbox ? undefined : (
        <div className={inherited ? 'opacity-60 focus-within:opacity-100' : undefined}>
          {TEXT_TYPES.has(param.type) ? (
            <ReferenceChip
              value={value}
              onChange={onChange}
              upstream={context.upstream}
              stepLabel={context.stepLabel}
              findings={findings}
              describedBy={describedBy}
              disabled={disabled}
              renderInput={(ref) => renderControl(mergeRefs(ref, controlRef))}
            />
          ) : (
            renderControl(controlRef)
          )}
        </div>
      )}
    </FieldBox>
  );
}

/** One handle for two refs: the chip's (focus after Clear) and the panel's (error jumps). */
function mergeRefs<T>(...refs: (Ref<T> | undefined)[]): Ref<T> {
  return (instance: T | null) => {
    for (const ref of refs) {
      if (typeof ref === 'function') ref(instance);
      else if (ref) (ref as { current: T | null }).current = instance;
    }
  };
}

/** Parameter types whose control reads other parameters' values, so they re-render with the draft. */
function readsSiblings(param: NodeFieldDescriptor): boolean {
  return (
    param.type === 'group' ||
    param.type === 'conditional' ||
    param.type === 'representation_type' ||
    // Its rows come from the sibling prompt reference (PromptSlotsField).
    param.type === 'prompt_slots' ||
    !!(param as { dependsOn?: string }).dependsOn
  );
}

/**
 * A box re-renders only when what it shows changes (N5: typing in one box of a large node
 * does not re-render the others). Callbacks are compared by nothing: the form recreates
 * them every render, and each one reaches the current draft through the form's dispatch,
 * so a stale closure writes the same thing a fresh one would.
 */
function sameBox(a: ParameterBoxProps, b: ParameterBoxProps): boolean {
  return (
    a.param === b.param &&
    a.parameters === b.parameters &&
    sameValue(a.value, b.value) &&
    (!readsSiblings(b.param) || sameValue(a.values, b.values)) &&
    sameValue(a.placement, b.placement) &&
    a.error === b.error &&
    sameValue(a.findings ?? [], b.findings ?? []) &&
    a.pinned === b.pinned &&
    a.factsKey === b.factsKey &&
    a.disabled === b.disabled &&
    a.changed === b.changed &&
    a.inherited === b.inherited &&
    a.context.upstream === b.context.upstream &&
    a.context.ownInstanceId === b.context.ownInstanceId
  );
}

export const ParameterBox = memo(ParameterBoxImpl, sameBox);
