/**
 * SettingsTab — the settings every step shares.
 *
 * Required: Step name and Reference name, with the rename preview. When it runs:
 * the join policy, for a step with inputs. If it fails: the on-failure choice when the
 * Failure output is linked, otherwise a fixed fact naming why. Timing: the time limit,
 * retries, the first wait and its multiplier, each showing what it inherits. Compute
 * stays a fact until deploy applies a step's sizing (P3.5). Note.
 *
 * Unset means "use the default": choosing the default option stores `null`, so the
 * saved body never carries a default as an override.
 */

import { useId, useRef, type ReactNode } from 'react';
import type { Key } from 'react-aria-components';
import {
  Accordion,
  AccordionItem,
  Button,
  FieldBox,
  Input,
  NumberField,
  Select,
  SelectItem,
  StatusChip,
  TextArea,
} from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import {
  DEFAULT_JOIN_POLICY,
  DEFAULT_ON_FAILURE,
  JOIN_POLICIES,
  ON_FAILURE_OPTIONS,
} from '../../utils/joinPolicy';
import { firstFocusable } from '../../utils/firstFocusable';
import type { FieldControlHandle } from '../FieldControl';
import type { NodeComputeInfo, NodeStateDeclaration } from '../../api/nodeTypes';
import { NodeStateSection } from '../NodeStateSection';
import { declaredStateScopes } from '../../utils/nodeState';
import { FixedFactBox } from './FixedFactBox';
import { computeChoiceId, computeChoices, computeDefaultText } from './panelText';
import type { PanelStep } from './panelDraft';
import {
  STEP_ALIAS_KEY,
  STEP_BACKOFF_KEY,
  STEP_LABEL_KEY,
  STEP_NOTE_KEY,
  STEP_RETRIES_KEY,
  STEP_COMPUTE_KEY,
  STEP_TIMEOUT_KEY,
  STEP_WAIT_KEY,
} from './validatePanel';

const TIMING_KEYS = [STEP_TIMEOUT_KEY, STEP_RETRIES_KEY, STEP_WAIT_KEY, STEP_BACKOFF_KEY];

export type FailureState = 'choose' | 'not_linked' | 'no_port';

export interface SettingsFacts {
  maxRetries?: number;
  /** The pipeline's own retries, when it sets them: they come before the node's. */
  pipelineRetries?: number | null;
  compute?: NodeComputeInfo | null;
  /** The step runs no node code: it has no retrier, so Retries and the waits are a fact. */
  noRetrier?: boolean;
}

/** The wait multipliers a step may choose. */
export const BACKOFF_RATES = [1, 1.5, 2, 3] as const;

/** A parameter that decides whether the step fails (`decides_failure`), as its box shows it. */
export interface FailureParameter {
  name: string;
  /** Its label, translated. */
  label: string;
  /** The sentence for the draft's value, translated. */
  sentence: string;
}

export interface SettingsTabProps {
  step: PanelStep;
  onStepChange: (patch: Partial<PanelStep>) => void;
  /** The step as the panel opened it: the rename preview compares against it. */
  baselineAlias: string;
  /** References other steps hold to the opening alias. */
  renameCount: { count: number; steps: string[] };
  /** The step has an inbound edge: the join policy applies. */
  hasInputs: boolean;
  failure: FailureState;
  /** One box each under If it fails, for parameters that apply now. */
  failureParameters?: readonly FailureParameter[];
  /** Open Parameters at a field. */
  onGoToParameter?: (name: string) => void;
  /** A trigger has no time limit, retries or compute of its own. */
  isTrigger: boolean;
  facts: SettingsFacts;
  /** Errors keyed `step:label`, `step:alias`. */
  errors: Record<string, string>;
  expanded: ReadonlySet<Key>;
  onExpandedChange: (keys: Set<Key>) => void;
  registerControl?: (key: string, handle: FieldControlHandle | null) => void;
  disabled?: boolean;
  /**
   * The version's pipeline-state declaration (manifest `state`). A node that declares
   * state shows its scopes and maps each slot to a document (`state_documents`).
   */
  stateDeclaration?: NodeStateDeclaration | null;
}

export const SETTINGS_REQUIRED_GROUP = 'settings-required';

interface SettingBoxProps {
  name: string;
  label: string;
  required?: boolean;
  changed?: boolean;
  defaultText?: string;
  onUseDefault?: () => void;
  help?: ReactNode;
  error?: string;
  registerControl?: (key: string, handle: FieldControlHandle | null) => void;
  children: (ids: { labelId: string; describedBy: string }) => ReactNode;
}

function SettingBox({
  name,
  label,
  required,
  changed,
  defaultText,
  onUseDefault,
  help,
  error,
  registerControl,
  children,
}: SettingBoxProps) {
  const { t } = useI18n('workflows');
  const uid = useId();
  const labelId = `${uid}-label`;
  const statusId = `${uid}-status`;
  const helpId = `${uid}-help`;
  const controlRoot = useRef<HTMLDivElement>(null);
  const status = [
    t(required ? 'NODE_PANEL.STATUS.REQUIRED' : 'NODE_PANEL.STATUS.OPTIONAL'),
    changed ? t('NODE_PANEL.STATUS.CHANGED') : null,
    error ? t('NODE_PANEL.STATUS.ERROR', { message: error }) : null,
  ].filter(Boolean);
  return (
    <FieldBox
      data-param={name}
      role="group"
      aria-labelledby={labelId}
      status={error ? 'error' : undefined}
      label={
        <>
          <span id={labelId} className="text-sm font-medium text-[var(--color-text)]">
            {label}
          </span>
          {changed && <StatusChip kind="changed">{t('NODE_PANEL.CHIP.CHANGED')}</StatusChip>}
          {error && <StatusChip kind="error">{t('NODE_PANEL.CHIP.ERROR')}</StatusChip>}
          <span className="ml-auto flex items-center gap-2 text-xs text-[var(--color-text-secondary)]">
            {defaultText && <span>{defaultText}</span>}
            {changed && onUseDefault && (
              <Button
                variant="ghost"
                size="sm"
                aria-label={t('NODE_PANEL.FIELD.USE_DEFAULT_LABEL', { label })}
                onPress={onUseDefault}
              >
                {t('NODE_PANEL.FIELD.USE_DEFAULT')}
              </Button>
            )}
          </span>
        </>
      }
      help={
        help || error ? (
          <span id={helpId} className="flex flex-col gap-0.5">
            {error && <span className="text-danger">{error}</span>}
            {help}
          </span>
        ) : undefined
      }
    >
      <span id={statusId} className="sr-only">
        {status.join(', ')}
      </span>
      <div
        ref={(el) => {
          controlRoot.current = el;
          registerControl?.(
            name,
            el ? { focus: () => firstFocusable(controlRoot.current)?.focus() } : null
          );
        }}
      >
        {children({
          labelId,
          describedBy: [statusId, help || error ? helpId : null].filter(Boolean).join(' '),
        })}
      </div>
    </FieldBox>
  );
}

export function SettingsTab({
  step,
  onStepChange,
  baselineAlias,
  renameCount,
  hasInputs,
  failure,
  failureParameters = [],
  onGoToParameter,
  isTrigger,
  facts,
  errors,
  expanded,
  onExpandedChange,
  registerControl,
  disabled,
  stateDeclaration,
}: SettingsTabProps) {
  const { t } = useI18n('workflows');
  const renamed = step.alias !== baselineAlias;
  const notAvailable = t('NODE_PANEL.SETTINGS.NOT_AVAILABLE');
  const seconds = (count: number) => t('NODE_PANEL.SETTINGS.SECONDS', { count });
  const nodeTimeout = facts.compute?.default.timeoutSeconds;
  const computeItems = computeChoices(facts.compute, t);
  const inheritedRetries =
    facts.pipelineRetries !== undefined && facts.pipelineRetries !== null
      ? t('NODE_PANEL.FIELD.PIPELINE_DEFAULT', { value: facts.pipelineRetries })
      : t('NODE_PANEL.FIELD.NODE_DEFAULT', { value: facts.maxRetries ?? 0 });
  const number = (value: number) => (Number.isNaN(value) ? null : value);

  // The two names side by side when the panel is wide enough;
  // stacked in a narrow panel.
  const requiredFields = (
    <div className="@container">
      <div className="grid grid-cols-1 items-start gap-2 @[480px]:grid-cols-2">
        <SettingBox
          name={STEP_LABEL_KEY}
          label={t('NODE_PANEL.SETTINGS.STEP_NAME')}
          required
          help={t('NODE_PANEL.SETTINGS.STEP_NAME_HELP')}
          error={errors[STEP_LABEL_KEY]}
          registerControl={registerControl}
        >
          {({ labelId, describedBy }) => (
            <Input
              aria-labelledby={labelId}
              aria-describedby={describedBy}
              aria-required
              value={step.label}
              maxLength={60}
              isDisabled={disabled}
              // The Reference name never follows the Step name.
              onChange={(label) => onStepChange({ label })}
            />
          )}
        </SettingBox>
        <SettingBox
          name={STEP_ALIAS_KEY}
          label={t('NODE_PANEL.SETTINGS.REFERENCE_NAME')}
          required
          changed={renamed}
          help={
            <>
              <span>{t('NODE_PANEL.SETTINGS.REFERENCE_NAME_HELP')}</span>
              {renamed && (
                <span className="text-[var(--color-text)]">
                  {renameCount.count > 0
                    ? t('NODE_PANEL.SETTINGS.RENAME_PREVIEW', {
                        count: renameCount.count,
                        steps: renameCount.steps.join(', '),
                      })
                    : t('NODE_PANEL.SETTINGS.RENAME_NONE')}
                </span>
              )}
            </>
          }
          error={errors[STEP_ALIAS_KEY]}
          registerControl={registerControl}
        >
          {({ labelId, describedBy }) => (
            <Input
              aria-labelledby={labelId}
              aria-describedby={describedBy}
              aria-required
              className="font-mono"
              value={step.alias}
              maxLength={32}
              isDisabled={disabled}
              onChange={(alias) =>
                onStepChange({ alias: alias.toLowerCase().replace(/[\s-]/g, '_') })
              }
            />
          )}
        </SettingBox>
      </div>
    </div>
  );
  // A trigger has only the names to set: one group, so no card to open first.
  const onlyNames = isTrigger && !hasInputs;

  return (
    <div className="flex flex-col gap-3">
      {onlyNames ? (
        requiredFields
      ) : (
        <Accordion
          variant="card"
          allowsMultipleExpanded
          expandedKeys={expanded}
          onExpandedChange={onExpandedChange}
        >
          <AccordionItem
            id={SETTINGS_REQUIRED_GROUP}
            title={t('NODE_PANEL.SETTINGS.GROUP.REQUIRED')}
            hasProblem={!!errors[STEP_LABEL_KEY] || !!errors[STEP_ALIAS_KEY]}
          >
            {requiredFields}
          </AccordionItem>

          {!isTrigger && (
            <AccordionItem
              id="settings-timing"
              title={t('NODE_PANEL.SETTINGS.GROUP.TIMING')}
              hasProblem={TIMING_KEYS.some((k) => !!errors[k])}
            >
              <div className="flex flex-col gap-2">
                {facts.compute ? (
                  <SettingBox
                    name={STEP_TIMEOUT_KEY}
                    label={t('NODE_PANEL.SETTINGS.TIMEOUT')}
                    changed={step.timeoutSeconds !== null}
                    defaultText={
                      nodeTimeout !== undefined
                        ? t('NODE_PANEL.FIELD.NODE_DEFAULT', { value: seconds(nodeTimeout) })
                        : undefined
                    }
                    onUseDefault={() => onStepChange({ timeoutSeconds: null })}
                    help={t('NODE_PANEL.SETTINGS.TIMEOUT_HELP')}
                    error={errors[STEP_TIMEOUT_KEY]}
                    registerControl={registerControl}
                  >
                    {({ labelId, describedBy }) => (
                      <NumberField
                        aria-labelledby={labelId}
                        aria-describedby={describedBy}
                        unit="s"
                        minValue={1}
                        step={1}
                        value={step.timeoutSeconds ?? nodeTimeout ?? NaN}
                        isDisabled={disabled}
                        onChange={(value) => onStepChange({ timeoutSeconds: number(value) })}
                      />
                    )}
                  </SettingBox>
                ) : (
                  <FixedFactBox
                    kind="fixed-lock"
                    label={t('NODE_PANEL.SETTINGS.TIMEOUT')}
                    value={t('NODE_PANEL.SETTINGS.COMPUTE_NONE')}
                  />
                )}
                {facts.noRetrier ? (
                  <FixedFactBox
                    kind="fixed-lock"
                    label={t('NODE_PANEL.SETTINGS.RETRIES')}
                    value={t('NODE_PANEL.SETTINGS.NOT_RETRIED')}
                  />
                ) : (
                  <>
                    <SettingBox
                      name={STEP_RETRIES_KEY}
                      label={t('NODE_PANEL.SETTINGS.RETRIES')}
                      changed={step.maxAttempts !== null}
                      defaultText={inheritedRetries}
                      onUseDefault={() => onStepChange({ maxAttempts: null })}
                      help={t('NODE_PANEL.SETTINGS.RETRIES_HELP')}
                      error={errors[STEP_RETRIES_KEY]}
                      registerControl={registerControl}
                    >
                      {({ labelId, describedBy }) => (
                        <NumberField
                          aria-labelledby={labelId}
                          aria-describedby={describedBy}
                          minValue={0}
                          maxValue={5}
                          step={1}
                          value={step.maxAttempts ?? facts.pipelineRetries ?? facts.maxRetries ?? 0}
                          isDisabled={disabled}
                          onChange={(value) => onStepChange({ maxAttempts: number(value) })}
                        />
                      )}
                    </SettingBox>
                    <SettingBox
                      name={STEP_WAIT_KEY}
                      label={t('NODE_PANEL.SETTINGS.FIRST_WAIT')}
                      changed={step.intervalSeconds !== null}
                      defaultText={t('NODE_PANEL.FIELD.DEFAULT', { value: seconds(30) })}
                      onUseDefault={() => onStepChange({ intervalSeconds: null })}
                      help={t('NODE_PANEL.SETTINGS.FIRST_WAIT_HELP')}
                      error={errors[STEP_WAIT_KEY]}
                      registerControl={registerControl}
                    >
                      {({ labelId, describedBy }) => (
                        <NumberField
                          aria-labelledby={labelId}
                          aria-describedby={describedBy}
                          unit="s"
                          minValue={1}
                          maxValue={3600}
                          step={1}
                          value={step.intervalSeconds ?? 30}
                          isDisabled={disabled}
                          onChange={(value) => onStepChange({ intervalSeconds: number(value) })}
                        />
                      )}
                    </SettingBox>
                    <SettingBox
                      name={STEP_BACKOFF_KEY}
                      label={t('NODE_PANEL.SETTINGS.BACKOFF')}
                      changed={step.backoffRate !== null}
                      defaultText={t('NODE_PANEL.FIELD.DEFAULT', {
                        value: t('NODE_PANEL.SETTINGS.TIMES', { value: 2 }),
                      })}
                      onUseDefault={() => onStepChange({ backoffRate: null })}
                      help={t('NODE_PANEL.SETTINGS.BACKOFF_HELP')}
                      error={errors[STEP_BACKOFF_KEY]}
                      registerControl={registerControl}
                    >
                      {({ labelId, describedBy }) => (
                        <Select
                          aria-labelledby={labelId}
                          aria-describedby={describedBy}
                          selectedKey={String(step.backoffRate ?? 2)}
                          isDisabled={disabled}
                          onSelectionChange={(key) =>
                            onStepChange({ backoffRate: key === null ? null : Number(key) })
                          }
                          items={BACKOFF_RATES.map((rate) => ({ id: String(rate), rate }))}
                        >
                          {(item) => (
                            <SelectItem id={item.id}>
                              {t('NODE_PANEL.SETTINGS.TIMES', { value: item.rate })}
                            </SelectItem>
                          )}
                        </Select>
                      )}
                    </SettingBox>
                  </>
                )}
              </div>
            </AccordionItem>
          )}

          {hasInputs && (
            <AccordionItem id="settings-when" title={t('NODE_PANEL.SETTINGS.GROUP.WHEN')}>
              <SettingBox
                name="step:joinPolicy"
                label={t('NODE_PANEL.JOIN.LABEL')}
                changed={step.joinPolicy !== null}
                defaultText={t('NODE_PANEL.FIELD.DEFAULT', {
                  value: t('NODE_PANEL.JOIN.ALL_SUCCESS'),
                })}
                onUseDefault={() => onStepChange({ joinPolicy: null })}
                help={t('NODE_PANEL.SETTINGS.JOIN_HELP')}
                registerControl={registerControl}
              >
                {({ labelId, describedBy }) => (
                  <Select
                    aria-labelledby={labelId}
                    aria-describedby={describedBy}
                    selectedKey={step.joinPolicy ?? DEFAULT_JOIN_POLICY}
                    isDisabled={disabled}
                    onSelectionChange={(key) => {
                      const id = String(key ?? DEFAULT_JOIN_POLICY);
                      onStepChange({ joinPolicy: id === DEFAULT_JOIN_POLICY ? null : id });
                    }}
                    items={JOIN_POLICIES.map((p) => ({ id: p.id, labelKey: p.labelKey }))}
                  >
                    {(item) => <SelectItem id={item.id}>{t(item.labelKey)}</SelectItem>}
                  </Select>
                )}
              </SettingBox>
            </AccordionItem>
          )}

          {declaredStateScopes(stateDeclaration).length > 0 && (
            <AccordionItem id="settings-state" title={t('STATE.NODE_SECTION')}>
              <NodeStateSection
                declaration={stateDeclaration}
                documents={step.stateDocuments ?? {}}
                onDocumentChange={(slot, name) =>
                  onStepChange({ stateDocuments: { ...(step.stateDocuments ?? {}), [slot]: name } })
                }
              />
            </AccordionItem>
          )}

          {!isTrigger && (
            <AccordionItem id="settings-failure" title={t('NODE_PANEL.SETTINGS.GROUP.FAILURE')}>
              {failure === 'choose' ? (
                <SettingBox
                  name="step:onFailure"
                  label={t('NODE_PANEL.ON_FAILURE.LABEL')}
                  changed={step.onFailure !== null}
                  defaultText={t('NODE_PANEL.FIELD.DEFAULT', {
                    value: t('NODE_PANEL.ON_FAILURE.FAIL'),
                  })}
                  onUseDefault={() => onStepChange({ onFailure: null })}
                  help={t('NODE_PANEL.SETTINGS.ON_FAILURE_HELP')}
                  registerControl={registerControl}
                >
                  {({ labelId, describedBy }) => (
                    <Select
                      aria-labelledby={labelId}
                      aria-describedby={describedBy}
                      selectedKey={step.onFailure ?? DEFAULT_ON_FAILURE}
                      isDisabled={disabled}
                      onSelectionChange={(key) => {
                        const id = String(key ?? DEFAULT_ON_FAILURE);
                        onStepChange({ onFailure: id === DEFAULT_ON_FAILURE ? null : id });
                      }}
                      items={ON_FAILURE_OPTIONS.map((p) => ({ id: p.id, labelKey: p.labelKey }))}
                    >
                      {(item) => <SelectItem id={item.id}>{t(item.labelKey)}</SelectItem>}
                    </Select>
                  )}
                </SettingBox>
              ) : (
                <FixedFactBox
                  kind="fixed-lock"
                  label={t('NODE_PANEL.ON_FAILURE.LABEL')}
                  value={t('NODE_PANEL.SETTINGS.ON_FAILURE_FIXED')}
                  reason={t(
                    failure === 'no_port'
                      ? 'NODE_PANEL.SETTINGS.ON_FAILURE_NO_PORT'
                      : 'NODE_PANEL.SETTINGS.ON_FAILURE_NOT_LINKED'
                  )}
                />
              )}
              {failureParameters.map((param) => (
                <FieldBox
                  key={param.name}
                  data-failure-param={param.name}
                  data-fact=""
                  role="group"
                  aria-label={param.label}
                  className="mt-2"
                  label={
                    <>
                      <span className="text-sm font-medium text-[var(--color-text)]">
                        {param.label}
                      </span>
                      <StatusChip kind="fixed-link">{t('NODE_PANEL.CHIP.FIXED')}</StatusChip>
                    </>
                  }
                  help={
                    <span className="flex flex-wrap items-center gap-x-2">
                      <span className="text-[var(--color-text)]">{param.sentence}</span>
                      {onGoToParameter && (
                        <Button
                          variant="ghost"
                          size="sm"
                          className="h-auto px-1 py-0 text-xs"
                          aria-label={t('NODE_PANEL.SETTINGS.FAILURE_PARAM_GO_LABEL', {
                            field: param.label,
                          })}
                          onPress={() => onGoToParameter(param.name)}
                        >
                          {t('NODE_PANEL.SETTINGS.FAILURE_PARAM_GO')}
                        </Button>
                      )}
                    </span>
                  }
                />
              ))}
            </AccordionItem>
          )}

          {!isTrigger && (
            <AccordionItem id="settings-compute" title={t('NODE_PANEL.SETTINGS.GROUP.COMPUTE')}>
              {computeItems.length > 1 ? (
                <SettingBox
                  name={STEP_COMPUTE_KEY}
                  label={t(`NODE_PANEL.SETTINGS.COMPUTE_TYPE.${facts.compute!.type.toUpperCase()}`)}
                  changed={step.compute !== null}
                  defaultText={computeItems[0].label}
                  onUseDefault={() => onStepChange({ compute: null })}
                  help={t('NODE_PANEL.SETTINGS.COMPUTE_HELP')}
                  error={errors[STEP_COMPUTE_KEY]}
                  registerControl={registerControl}
                >
                  {({ labelId, describedBy }) => (
                    <Select
                      aria-labelledby={labelId}
                      aria-describedby={describedBy}
                      selectedKey={computeChoiceId(computeItems, step.compute)}
                      isDisabled={disabled}
                      onSelectionChange={(key) => {
                        const item = computeItems.find((i) => i.id === String(key));
                        onStepChange({ compute: item?.choice ?? null });
                      }}
                      items={computeItems}
                    >
                      {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
                    </Select>
                  )}
                </SettingBox>
              ) : (
                <FixedFactBox
                  kind="fixed-lock"
                  label={
                    facts.compute
                      ? t(`NODE_PANEL.SETTINGS.COMPUTE_TYPE.${facts.compute.type.toUpperCase()}`)
                      : t('NODE_PANEL.SETTINGS.GROUP.COMPUTE')
                  }
                  value={computeDefaultText(facts.compute, t)}
                  reason={facts.compute ? notAvailable : null}
                />
              )}
            </AccordionItem>
          )}

          {!isTrigger && (
            <AccordionItem
              id="settings-note"
              title={t('NODE_PANEL.SETTINGS.GROUP.NOTE')}
              hasProblem={!!errors[STEP_NOTE_KEY]}
            >
              <SettingBox
                name={STEP_NOTE_KEY}
                label={t('NODE_PANEL.SETTINGS.NOTE')}
                changed={!!step.note}
                help={t('NODE_PANEL.SETTINGS.NOTE_HELP')}
                error={errors[STEP_NOTE_KEY]}
                registerControl={registerControl}
              >
                {({ labelId, describedBy }) => (
                  <TextArea
                    aria-labelledby={labelId}
                    aria-describedby={describedBy}
                    rows={3}
                    value={step.note ?? ''}
                    isDisabled={disabled}
                    onChange={(note) => onStepChange({ note: note === '' ? null : note })}
                  />
                )}
              </SettingBox>
            </AccordionItem>
          )}
        </Accordion>
      )}
    </div>
  );
}
