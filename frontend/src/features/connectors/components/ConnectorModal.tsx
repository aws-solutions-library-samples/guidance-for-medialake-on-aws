/**
 * ConnectorModal Component
 *
 * Wizard modal for creating a connector, rendered from the chosen type's declaration:
 * 1. Select Type → 2. Settings (name, description and the type's declared settings,
 * in the node settings form) → 3. Review → create
 * `{name, description, connectorType, config}`.
 *
 * A type whose version declares `source_preview` gets a **Sources** step between Settings
 * and Review, for a holder of `connectors:create`: it previews the store's Sources through
 * the integration the settings name, so the content can be checked before the connector
 * exists. It submits nothing; sources are watched from Add source afterwards.
 *
 * The type tiles come from the connector catalog; only types on the declared model can
 * be created.
 *
 * Nothing here knows a connector type. The service validates the settings against the
 * same declaration, and a refusal names each problem by path: shown beside its setting
 * when one matches, otherwise as a list.
 */

import { useState, useCallback, useMemo, useRef } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import {
  Button,
  Input,
  Spinner,
  TextArea,
  Dialog,
  Surface,
} from '@/shared/components/ui/primitives';
import { Label } from '@/config/design-system';
import clsx from 'clsx';
import { useI18n } from '@/i18n';
import { AlertTriangle, CheckCircle, Database } from 'lucide-react';
import { ApiError } from '@/shared/api';
import { NodeForm } from '@/features/workflow-canvas/components/NodeForm';
import { formParameters, type NodeFieldDescriptor } from '@/features/workflow-canvas/api/nodeTypes';
import {
  jsonSchemaToZod,
  type JSONSchema7,
} from '@/features/workflow-canvas/utils/jsonSchemaToZod';
import { manifestAwareT } from '@/features/workflow-canvas/utils/manifestText';
import type { ConnectorTypeEntry, CreateConnectorInput } from '../types';
import { useConnectorCatalog } from '../api';
import { newIdempotencyKey } from '../model/provisioning';
import { useCopyTargetCandidates } from '../api/copyTargets';
import { useAuthUser } from '@/features/auth/store/authStore';
import { PermissionGate, usePermission } from '@/authorization';
import { WizardSourcesStep } from './sources/WizardSourcesStep';
import { previewIntegrationId } from './sources/sourcePreview';
import { ConnectorSettingsList } from './ConnectorSettingsList';
import { EventPackageNotice } from './EventPackageNotice';
import { eventPackageFor } from '../config/eventPackages';
import { useEventPackageState } from '../api/eventPackage';
import {
  connectorTypeDescription,
  connectorTypeLabel,
  problemsByField,
  refusalProblems,
  translatedProblems,
  settingsForRequest,
  type SettingProblem,
} from '../model/settings';
import {
  defaultCopyTarget,
  refusalMessageKey,
  newCopyFolder,
  suggestedCopyPrefix,
  withCopyTargetDefaults,
  withCopyTargetPicker,
} from '../model/copyTarget';

export interface ConnectorModalProps {
  isOpen: boolean;
  onClose: () => void;
  /**
   * Create the connector. A returned promise that rejects with the service's refusal
   * keeps the wizard open and shows what was refused.
   */
  onCreate: (input: CreateConnectorInput) => void | Promise<unknown>;
  isPending?: boolean;
}

type WizardStep = 'type' | 'settings' | 'sources' | 'review';

const STEPS: readonly WizardStep[] = ['type', 'settings', 'review'];
/** For a type that declares `source_preview`, shown to a holder of `connectors:create`. */
const STEPS_WITH_SOURCES: readonly WizardStep[] = ['type', 'settings', 'sources', 'review'];

/** A create the service refused, for the settings it was refused for. */
interface Refusal {
  /** Problems a setting shows beside itself, by field path. */
  byField: Record<string, string>;
  /** Problems no setting matches, and the refusal's own message when it named none. */
  unplaced: SettingProblem[];
  /** The settings that were refused (JSON): the field errors apply only while unchanged. */
  config: string;
}

const slideVariants = {
  enter: { opacity: 0, x: 30 },
  center: { opacity: 1, x: 0 },
  exit: { opacity: 0, x: -30 },
};

const noop = () => undefined;

export function ConnectorModal({ isOpen, onClose, onCreate, isPending }: ConnectorModalProps) {
  const { t } = useI18n(['settings', 'common']);

  const [step, setStep] = useState<WizardStep>('type');
  const [selectedType, setSelectedType] = useState<string | null>(null);
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  // What the settings form emitted, for the chosen type; null until it has.
  const [configValues, setConfigValues] = useState<Record<string, unknown> | null>(null);
  const [refusal, setRefusal] = useState<Refusal | null>(null);
  const [isCreating, setIsCreating] = useState(false);
  // One key per wizard open: any send of this create, a second press after a timeout
  // included, carries it, so the API answers with the first answer instead of making a
  // second connector. A new open of the wizard (a remount) draws a new one.
  const [idempotencyKey, setIdempotencyKey] = useState(() => newIdempotencyKey());

  const { data: catalog, isLoading: isCatalogLoading } = useConnectorCatalog();
  // Only a type on the declared model has settings this wizard can render and the
  // service can validate; an undeclared one cannot be created at all.
  const entries = (catalog ?? []).filter((entry) => entry.declared);
  const entry: ConnectorTypeEntry | undefined =
    entries.find((candidate) => candidate.connectorType === selectedType) ?? entries[0];

  // A type that copies into another connector's bucket: its target setting is a pick
  // from the tenant's connectors, and the path starts from where that target allows.
  const copyTarget = entry?.copyTarget ?? null;
  const { candidates, isReady: targetsReady } = useCopyTargetCandidates(copyTarget, isOpen);
  const tenantId = useAuthUser()?.tenantId ?? null;
  // The form is remounted when the path is re-suggested for another target.
  const [pathEpoch, setPathEpoch] = useState(0);
  const lastTarget = useRef<unknown>(undefined);
  const lastSuggestion = useRef('');
  // One random folder per wizard, so the default path is this connector's own.
  const copyFolder = useMemo(
    () => newCopyFolder(entry?.connectorType ?? ''),
    [entry?.connectorType]
  );

  const parameters = useMemo(
    () =>
      withCopyTargetPicker(formParameters(entry?.parameters), copyTarget, candidates, (c) =>
        c.ownership === 'managed'
          ? t('CONNECTORS.COPY_TARGET.MANAGED_OPTION', { name: c.name })
          : c.name
      ),
    [entry, copyTarget, candidates, t]
  );
  const zodSchema = useMemo(
    () => jsonSchemaToZod((entry?.configSchema ?? {}) as JSONSchema7),
    [entry]
  );
  const values =
    configValues ??
    withCopyTargetDefaults(
      entry?.defaults ?? {},
      copyTarget,
      defaultCopyTarget(candidates),
      tenantId,
      copyFolder
    );
  const config = settingsForRequest(parameters, values);
  const configJson = JSON.stringify(config);
  const isConfigValid = zodSchema.safeParse(config).success;
  // A refusal's field errors describe the settings that were sent; once the person
  // changes them, the form's own validation speaks instead.
  const fieldErrors = refusal && refusal.config === configJson ? refusal.byField : undefined;

  // A type whose connectors only publish events needs the package that processes them;
  // the wizard says so before the connector exists.
  const eventPackage = eventPackageFor(entry?.connectorType, entry?.capabilities);
  const eventPackageState = useEventPackageState(isOpen ? eventPackage : null);

  const { can } = usePermission();
  const withSources =
    can('create', 'Connector') && (entry?.capabilities ?? []).includes('source_preview');
  const steps = withSources ? STEPS_WITH_SOURCES : STEPS;
  const stepIndex = steps.indexOf(step);

  // What the settings form emitted. Choosing another target moves the path to that
  // target's suggestion, unless the person typed their own.
  const handleValues = (next: Record<string, unknown>) => {
    setConfigValues(next);
    if (!copyTarget) return;
    const targetId = next[copyTarget.connector];
    if (lastTarget.current === undefined) {
      // The first emission: what the form started from.
      lastTarget.current = targetId;
      const start = candidates.find((c) => c.connectorId === targetId);
      lastSuggestion.current = suggestedCopyPrefix(start, tenantId, copyFolder);
      return;
    }
    if (targetId === lastTarget.current) return;
    lastTarget.current = targetId;
    const path = next[copyTarget.prefix];
    if (path && path !== lastSuggestion.current) return;
    const target = candidates.find((c) => c.connectorId === targetId);
    const suggestion = suggestedCopyPrefix(target, tenantId, copyFolder);
    lastSuggestion.current = suggestion;
    if (suggestion === path) return;
    setConfigValues({ ...next, [copyTarget.prefix]: suggestion });
    setPathEpoch((epoch) => epoch + 1);
  };

  const handleClose = useCallback(() => {
    setStep('type');
    setSelectedType(null);
    setName('');
    setDescription('');
    setConfigValues(null);
    setRefusal(null);
    lastTarget.current = undefined;
    lastSuggestion.current = '';
    setIdempotencyKey(newIdempotencyKey());
    onClose();
  }, [onClose]);

  const goNext = () => {
    // Leaving the type step pins the type shown as chosen (the first tile, when none
    // was clicked), so a catalog refetch cannot swap the type the settings are entered for.
    if (step === 'type' && entry && !selectedType) setSelectedType(entry.connectorType);
    const idx = steps.indexOf(step);
    if (idx < steps.length - 1) setStep(steps[idx + 1]);
  };

  const goBack = () => {
    const idx = steps.indexOf(step);
    if (idx > 0) setStep(steps[idx - 1]);
  };

  const canProceed = (): boolean => {
    switch (step) {
      case 'type':
        return !!entry;
      case 'settings':
        return name.trim().length > 0 && isConfigValid;
      default:
        return true;
    }
  };

  const handleCreate = async () => {
    if (!entry || isCreating) return;
    const input: CreateConnectorInput = {
      name: name.trim(),
      description: description.trim() || undefined,
      connectorType: entry.connectorType,
      config,
      idempotencyKey,
    };
    setIsCreating(true);
    setRefusal(null);
    try {
      await onCreate(input);
    } catch (error) {
      // A refusal the platform names by code (a copy target, a webhook mode) is shown
      // in the user's language, beside the setting it is about.
      const codeKey = ApiError.isApiError(error) ? refusalMessageKey(error.code) : undefined;
      const problems = translatedProblems(refusalProblems(error), t).map((problem) =>
        codeKey ? { ...problem, message: t(codeKey) } : problem
      );
      const { byField, unplaced } = problemsByField(parameters, problems);
      const named = Object.keys(byField).length > 0 || unplaced.length > 0;
      // A refusal that names no problem still says why, in its own words when it has any.
      const refusedKey = ApiError.isApiError(error) ? refusalMessageKey(error.code) : undefined;
      const message = refusedKey
        ? t(refusedKey)
        : ApiError.isApiError(error) && !/^HTTP \d+ error$/.test(error.message)
          ? error.message
          : t('CONNECTORS.WIZARD.CREATE_REFUSED');
      setRefusal({
        byField,
        unplaced: named ? unplaced : [{ field: '', message }],
        config: configJson,
      });
      // The settings step is where a problem beside its setting can be seen and fixed.
      if (Object.keys(byField).length > 0) setStep('settings');
    } finally {
      setIsCreating(false);
    }
  };

  const stepLabelKeys: Record<WizardStep, string> = {
    type: 'CONNECTORS.WIZARD.STEP_TYPE',
    settings: 'CONNECTORS.WIZARD.STEP_SETTINGS',
    sources: 'CONNECTORS.WIZARD.STEP_SOURCES',
    review: 'CONNECTORS.WIZARD.STEP_REVIEW',
  };
  const stepLabels = steps.map((s) => t(stepLabelKeys[s]));
  const typeLabel = entry ? connectorTypeLabel(entry.connectorType, entry) : '';
  const isBusy = !!isPending || isCreating;

  return (
    <Dialog
      isOpen={isOpen}
      onClose={handleClose}
      size="xl"
      aria-label={t('CONNECTORS.WIZARD.TITLE')}
    >
      <div data-testid="connector-modal" data-onboarding="connectors-wizard">
        <div className="space-y-3 mb-4">
          <h2 className="text-xl font-semibold text-text">{t('CONNECTORS.WIZARD.TITLE')}</h2>
          {/* Step indicator */}
          <div
            className="flex items-center gap-2"
            role="progressbar"
            aria-valuenow={stepIndex + 1}
            aria-valuemin={1}
            aria-valuemax={steps.length}
          >
            {stepLabels.map((label, i) => (
              <div key={label} className="flex items-center gap-2">
                <div
                  className={clsx(
                    'w-7 h-7 rounded-full flex items-center justify-center text-xs font-medium transition-colors',
                    i <= stepIndex
                      ? 'bg-primary text-text-on-primary'
                      : 'bg-text/10 text-text-secondary'
                  )}
                >
                  {i < stepIndex ? <CheckCircle className="w-4 h-4" /> : i + 1}
                </div>
                <span
                  className={clsx(
                    'text-xs hidden sm:inline',
                    i <= stepIndex ? 'text-text font-medium' : 'text-text-secondary'
                  )}
                >
                  {label}
                </span>
                {i < steps.length - 1 && (
                  <div className={clsx('w-6 h-px', i < stepIndex ? 'bg-primary' : 'bg-border')} />
                )}
              </div>
            ))}
          </div>
        </div>

        <div className="min-h-64">
          <AnimatePresence mode="wait">
            <motion.div
              key={step}
              variants={slideVariants}
              initial="enter"
              animate="center"
              exit="exit"
              transition={{ duration: 0.25 }}
            >
              {step === 'type' && (
                <StepSelectType
                  t={t}
                  selected={entry?.connectorType ?? null}
                  entries={entries}
                  isLoading={isCatalogLoading}
                  onSelect={(type) => {
                    // Always pinned, so a catalog refetch cannot swap the type the
                    // settings were entered for.
                    setSelectedType(type);
                    if (type === entry?.connectorType) return;
                    // Another type is another set of settings.
                    setConfigValues(null);
                    setRefusal(null);
                  }}
                />
              )}
              {step === 'settings' && entry && (
                <div className="space-y-4 py-2" data-testid="connector-modal-settings">
                  <div className="space-y-1.5">
                    <Label className="text-sm font-medium text-text">
                      {t('CONNECTORS.CONNECTOR_NAME')}
                      <span className="text-danger ml-1">*</span>
                    </Label>
                    <Input
                      value={name}
                      onChange={setName}
                      aria-label={t('CONNECTORS.CONNECTOR_NAME')}
                      data-testid="connector-modal-name"
                    />
                  </div>
                  <div className="space-y-1.5">
                    <Label className="text-sm font-medium text-text">
                      {t('CONNECTORS.DESCRIPTION')}
                    </Label>
                    <TextArea
                      value={description}
                      onChange={setDescription}
                      rows={2}
                      aria-label={t('CONNECTORS.DESCRIPTION')}
                      data-testid="connector-modal-description"
                    />
                  </div>
                  {refusal && refusal.unplaced.length > 0 && (
                    <RefusalNotice t={t} problems={refusal.unplaced} />
                  )}
                  {targetsReady ? (
                    <NodeForm
                      // A type's form starts from its own defaults; coming back to this
                      // step resumes from what was entered.
                      key={`${entry.connectorType}:${pathEpoch}`}
                      fields={parameters}
                      configSchema={entry.configSchema ?? undefined}
                      defaultValues={values}
                      hideActions
                      validateOnChange
                      onSubmit={noop}
                      onValuesChange={handleValues}
                      errors={fieldErrors}
                    />
                  ) : (
                    <Spinner size="sm" label={t('CONNECTORS.COPY_TARGET.LOADING')} />
                  )}
                </div>
              )}
              {step === 'sources' && entry && withSources && (
                <PermissionGate action="create" subject="Connector">
                  {eventPackage && (
                    <EventPackageNotice pkg={eventPackage} state={eventPackageState} />
                  )}
                  <WizardSourcesStep integrationId={previewIntegrationId(parameters, config)} />
                </PermissionGate>
              )}
              {step === 'review' && entry && (
                <div className="space-y-4 py-2" data-testid="connector-modal-review">
                  <p className="text-sm text-text-secondary">
                    {t('CONNECTORS.WIZARD.REVIEW_SUMMARY')}
                  </p>
                  {eventPackage && (
                    <EventPackageNotice pkg={eventPackage} state={eventPackageState} />
                  )}
                  {refusal && (
                    <RefusalNotice
                      t={t}
                      problems={[
                        ...Object.entries(refusal.byField).map(([field, message]) => ({
                          field,
                          message,
                        })),
                        ...refusal.unplaced,
                      ]}
                      parameters={parameters}
                    />
                  )}
                  {/* Nested inside the wizard modal (already glass) — flat `raised` tier
                      avoids the double-backdrop smear. */}
                  <Surface variant="raised" className="p-4">
                    <ReviewRow label={t('CONNECTORS.WIZARD.REVIEW_TYPE')} value={typeLabel} />
                    <ReviewRow label={t('CONNECTORS.CONNECTOR_NAME')} value={name.trim()} />
                    {description.trim() && (
                      <ReviewRow label={t('CONNECTORS.DESCRIPTION')} value={description.trim()} />
                    )}
                    {/* Every setting that will be sent, as the type labels it; an empty
                        optional one is not sent and not listed. */}
                    <ConnectorSettingsList
                      parameters={parameters}
                      config={config}
                      skipEmpty="optional"
                      resolveLabels
                      data-testid="connector-modal-review-settings"
                    />
                  </Surface>
                </div>
              )}
            </motion.div>
          </AnimatePresence>
        </div>

        <div className="flex justify-end gap-2 pt-4">
          {stepIndex > 0 ? (
            <Button variant="ghost" onPress={goBack} className="text-text-secondary">
              {t('ACTIONS.BACK')}
            </Button>
          ) : (
            <Button variant="ghost" onPress={handleClose} className="text-text-secondary">
              {t('ACTIONS.CANCEL')}
            </Button>
          )}
          {step === 'review' ? (
            <Button
              onPress={() => void handleCreate()}
              // A second press while the create is in flight would create it twice.
              isDisabled={isBusy}
              isPending={isBusy}
              variant="primary"
              data-testid="connector-modal-create-btn"
            >
              {/* The button is disabled while creating; without a label it read as an
                  empty, dimmed box for the several seconds provisioning takes. */}
              {isPending ? (
                <>
                  <Spinner size="sm" />
                  {t('common:ACTIONS.CREATING')}
                </>
              ) : (
                t('ACTIONS.CREATE')
              )}
            </Button>
          ) : (
            <Button
              onPress={goNext}
              isDisabled={!canProceed()}
              className="bg-primary text-text-on-primary"
            >
              {t('ACTIONS.NEXT')}
            </Button>
          )}
        </div>
      </div>
    </Dialog>
  );
}

// Step Sub-Components

function StepSelectType({
  t,
  selected,
  entries,
  isLoading,
  onSelect,
}: {
  t: (key: string, opts?: Record<string, unknown>) => string;
  selected: string | null;
  entries: ConnectorTypeEntry[];
  isLoading: boolean;
  onSelect: (type: string) => void;
}) {
  if (isLoading) {
    return <Spinner size="sm" label={t('CONNECTORS.WIZARD.LOADING_PROVIDERS')} />;
  }
  if (entries.length === 0) {
    return (
      <p className="text-sm text-text-secondary py-2" data-testid="connector-modal-no-providers">
        {t('CONNECTORS.WIZARD.NO_PROVIDERS')}
      </p>
    );
  }
  return (
    <div className="space-y-3 py-2">
      <p className="text-sm text-text-secondary">{t('CONNECTORS.WIZARD.SELECT_PROVIDER')}</p>
      <div className="grid grid-cols-1 gap-3">
        {entries.map((entry) => {
          const type = entry.connectorType;
          return (
            <button
              key={type}
              type="button"
              onClick={() => onSelect(type)}
              aria-pressed={selected === type}
              className={clsx(
                'p-4 flex items-center gap-4 cursor-pointer text-left',
                // Raised tier: inside the glass modal — no second backdrop
                // blur/grain layer (glass-on-glass reads muddy).
                'rounded-2xl border bg-surface-raised-bg border-surface-raised-border',
                'shadow-[var(--surface-raised-shadow)]',
                'focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none',
                selected === type && 'ring-2 ring-primary/50'
              )}
            >
              <div className="w-10 h-10 rounded-lg flex items-center justify-center bg-primary/15 text-primary shrink-0">
                <Database className="w-5 h-5" aria-hidden="true" />
              </div>
              <div className="min-w-0">
                <p className="text-sm font-semibold text-text">{connectorTypeLabel(type, entry)}</p>
                <p className="text-xs text-text-secondary">{connectorTypeDescription(entry)}</p>
              </div>
              {selected === type && (
                <CheckCircle className="w-5 h-5 text-primary ml-auto shrink-0" />
              )}
            </button>
          );
        })}
      </div>
    </div>
  );
}

function ReviewRow({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-start justify-between gap-4 py-2 border-b border-border/30">
      <span className="text-xs text-text-secondary shrink-0">{label}</span>
      <span className="text-sm text-text text-right break-all">{value}</span>
    </div>
  );
}

/** What the service refused: each problem, led by its setting's label when one matches. */
function RefusalNotice({
  t,
  problems,
  parameters = [],
}: {
  t: (key: string, opts?: Record<string, unknown>) => string;
  problems: SettingProblem[];
  parameters?: readonly NodeFieldDescriptor[];
}) {
  const mt = manifestAwareT(t);
  const labelFor = (path: string): string | undefined => {
    let fields = parameters;
    let label: string | undefined;
    for (const segment of path.split('.')) {
      const field = fields.find((candidate) => candidate.name === segment);
      if (!field) break;
      label = label ? `${label} › ${mt(field.label)}` : mt(field.label);
      fields = field.type === 'group' ? (field.children ?? []) : [];
    }
    return label;
  };
  return (
    <div
      role="alert"
      className="flex items-start gap-2 rounded-lg border border-danger/40 bg-danger/10 p-3"
      data-testid="connector-modal-refusal"
    >
      <AlertTriangle className="w-4 h-4 text-danger shrink-0 mt-0.5" aria-hidden="true" />
      <div className="min-w-0 space-y-1">
        <p className="text-sm font-medium text-danger">{t('CONNECTORS.WIZARD.REFUSED_TITLE')}</p>
        <ul className="space-y-0.5 text-xs text-text-secondary">
          {problems.map((problem, index) => {
            // A path no setting matches is still worth naming (`name`, an unknown key).
            const label = problem.field ? (labelFor(problem.field) ?? problem.field) : undefined;
            return (
              <li key={`${problem.field}-${index}`}>
                {label ? `${label}: ${problem.message}` : problem.message}
              </li>
            );
          })}
        </ul>
      </div>
    </div>
  );
}
