/**
 * The import route page — preview, supply variables, submit (UJ-1 steps 3–5).
 *
 * One of the four template addresses: `/workflows/templates/{entryId}/import?job=`.
 * Before submission it renders the **preview envelope** — the same job-shaped
 * document a submitted job renders, through the same components (
 * "one renderer serves preview, the running job and the rollback confirmation").
 * After submission it carries `?job=` and renders the job itself, so this
 * address and `/workflows/templates/imports/{jobId}` deliberately show the same
 * job.
 *
 * Three server-verbatim rules:
 *
 * - The plan table, the missing-variables list, `wouldPark` and eligibility are
 *   rendered exactly as returned. Editing a variable re-previews; the missing
 *   set shrinking is the server's answer, never a client-side diff.
 * - Binding requirements are shown read-only here. Resolving them is the parked
 *   job's surface (`BindingResolutionPanel`) — one resolution surface, not two.
 * - No import proceeds past a blocked eligibility: the server refuses, and the
 *   button is withheld because the banner already explains why.
 */
import { useNavigate } from '@tanstack/react-router';
import { useEffect, useRef, useState } from 'react';

import { surfaceClasses } from '@/config/surface';
import { useI18n } from '@/i18n';
import { LearnMoreLink } from '@/features/help';
import {
  Breadcrumbs,
  Button,
  Input,
  Select,
  SelectItem,
  Spinner,
  Switch,
} from '@/shared/components/ui/primitives';
import { JsonEditor } from '@/shared/components/editor';
import { logger } from '@/utils/logger';

import { useEntryDetail, type EntryPlane } from './api';
import { useImportPreview, useSubmitImport, type SuppliedVariables } from './api/imports';
import { EligibilityBanner } from './components/EligibilityBanner';
import { InstallationResolutionPanel } from './components/InstallationResolutionPanel';
import { JobResourceTable } from './components/JobResourceTable';
import { JobDetailPage } from './JobDetailPage';
import type { ImportPlanWire, PlannedVariable } from './types';

/**
 * A planned variable as the preview envelope carries it.
 *
 * The wire shape lives in `types.ts` now rather than being restated here: this local
 * copy silently dropped `declaredBy` and `substituteInto`, so the two facts that answer
 * "what does this variable actually affect" never reached the page — a package's
 * variable surface is the union over its resources, which makes `declaredBy` the
 * difference between a name and a decision.
 */
type PlannedVariableWire = PlannedVariable;

type PreviewPlanWire = ImportPlanWire;

export interface ImportRoutePageProps {
  plane: EntryPlane;
  entryId: string;
  /** The exact version being imported — pinned, never resolved here. */
  version: string;
  /** Present after submission: this address then shows the job itself. */
  jobId?: string;
}

const PREVIEW_DEBOUNCE_MS = 400;

/** Model answers waiting cannot change: the server refuses the submit (`TEMPLATE-036`). */
const BLOCKING_MODEL_STATUSES: ReadonlySet<string> = new Set([
  'admin_required',
  'unavailable',
  'waiting',
  'refused',
  'conflict',
]);

export function ImportRoutePage({ plane, entryId, version, jobId }: ImportRoutePageProps) {
  const { t } = useI18n(['templates', 'common']);
  const navigate = useNavigate();
  const headingRef = useRef<HTMLHeadingElement>(null);

  const [values, setValues] = useState<SuppliedVariables>({});
  const [debouncedValues, setDebouncedValues] = useState<SuppliedVariables>({});

  useEffect(() => {
    const handle = setTimeout(() => setDebouncedValues(values), PREVIEW_DEBOUNCE_MS);
    return () => clearTimeout(handle);
  }, [values]);

  const entry = useEntryDetail(plane, entryId);
  const preview = useImportPreview(plane, entryId, jobId ? null : version, debouncedValues);
  const submit = useSubmitImport(plane, entryId, version);

  useEffect(() => {
    headingRef.current?.focus();
  }, [entryId]);

  // After submission this address carries `?job=` and shows the job itself —
  // the same document the durable job address shows.
  if (jobId) {
    return <JobDetailPage jobId={jobId} />;
  }

  const envelope = preview.data;
  const plan = (envelope?.plan ?? {}) as PreviewPlanWire;
  const variables = plan.variables ?? [];
  const missing = new Set(plan.missingVariables ?? []);

  const onSubmit = () => {
    submit.mutate(supplied(values), {
      onSuccess: (job) => {
        if (!job.jobId) return;
        void navigate({
          to: '/workflows/templates/$entryId/import' as string,
          params: { entryId } as Record<string, string>,
          search: { plane, version, job: job.jobId } as Record<string, string>,
          replace: true,
        });
      },
      onError: (error) => logger.error('Import submission failed', { entryId, version, error }),
    });
  };

  return (
    <div className="mx-auto max-w-[1080px] space-y-5 p-6">
      <Breadcrumbs
        aria-label={t('templates:BREADCRUMBS.LABEL')}
        items={[
          { label: t('templates:BREADCRUMBS.WORKFLOWS'), to: '/workflows/templates' },
          { label: t('templates:CATALOG.TITLE'), to: '/workflows/templates' },
          {
            label: entry.data?.name ?? entryId,
            to: '/workflows/templates/$entryId',
            params: { entryId },
            search: { plane },
          },
          { label: t('templates:IMPORT_PAGE.CRUMB') },
        ]}
      />

      <header className="space-y-1">
        <h1 ref={headingRef} tabIndex={-1} className="text-text text-2xl font-bold outline-none">
          {t('templates:IMPORT_PAGE.TITLE', { name: entry.data?.name ?? entryId })}
        </h1>
        <p className="text-text-secondary text-sm">
          {/* The exact version is the promise — mono, beside the prose. */}
          {t('templates:IMPORT_PAGE.SUBTITLE')}{' '}
          <span className="font-mono tabular-nums">{version}</span>
        </p>
      </header>

      {preview.isLoading && (
        <div className="flex items-center gap-2 text-sm">
          <Spinner size="sm" />
          <span className="text-text-secondary">{t('templates:IMPORT_PAGE.PREVIEWING')}</span>
        </div>
      )}

      {preview.isError && (
        <div role="alert" className={`${surfaceClasses('card')} p-4`}>
          <p className="text-text text-sm font-medium">
            {t('templates:IMPORT_PAGE.PREVIEW_FAILED')}
          </p>
          <p className="text-text-secondary mt-1 text-sm">
            {t('templates:IMPORT_PAGE.PREVIEW_FAILED_BODY')}
          </p>
        </div>
      )}

      {envelope && (
        <>
          {envelope.eligibility && (
            <EligibilityBanner
              eligibility={envelope.eligibility}
              held={
                envelope.installation?.executable === false || (plan.modelBlockers?.length ?? 0) > 0
              }
            />
          )}

          {variables.length > 0 && (
            <section className={surfaceClasses('card')}>
              <header className="border-b border-[var(--surface-border)] px-4 py-3">
                <h2 className="text-text text-sm font-semibold">
                  {t('templates:IMPORT_PAGE.VARIABLES')}
                </h2>
                {missing.size > 0 && (
                  <p className="mt-0.5 text-xs" style={{ color: 'var(--tier-warning-ink)' }}>
                    {t('templates:IMPORT_PAGE.MISSING_COUNT', { amount: missing.size })}
                  </p>
                )}
              </header>
              <div className="grid gap-4 p-4 sm:grid-cols-2">
                {variables.map((variable) => (
                  <VariableField
                    key={variable.name}
                    variable={variable}
                    missing={missing.has(variable.name)}
                    value={values[variable.name]}
                    onChange={(next) => setValues((prev) => ({ ...prev, [variable.name]: next }))}
                  />
                ))}
              </div>
            </section>
          )}

          <section className={surfaceClasses('card')}>
            <header className="border-b border-[var(--surface-border)] px-4 py-3">
              <h2 className="text-text text-sm font-semibold">{t('templates:IMPORT_PAGE.PLAN')}</h2>
              <p className="text-text-secondary mt-0.5 text-xs">
                {t('templates:IMPORT_PAGE.PLAN_HINT')} <LearnMoreLink chapter="02-first-pipeline" />
              </p>
            </header>
            <div className="p-4">
              {/* The same renderer the running job uses — the preview's rows ARE
                  the commitment the job will execute. The plan is passed
                  alongside because on a preview the outcome columns are all empty:
                  without it this table said "4 resources, pending" and the thing
                  being agreed to was not on screen. */}
              <JobResourceTable rows={envelope.resourceStates} plan={plan.resources} />
            </div>
          </section>

          {envelope.installation && <InstallationResolutionPanel summary={envelope.installation} />}

          {(plan.warnings?.length ?? 0) > 0 && (
            <section
              role="alert"
              className={`${surfaceClasses('raised')} p-4`}
              aria-labelledby="import-plan-warnings"
            >
              {/*
                Publishing defects the planner found — two resources declaring one
                variable with different types, or conflicting defaults. The planner
                deliberately reports rather than resolves them, and preview is the only
                surface where anyone can see them, so a declared-but-unrendered list was
                the whole mechanism failing silently.
              */}
              <p id="import-plan-warnings" className="text-text text-sm font-medium">
                {t('templates:IMPORT_PAGE.WARNINGS_TITLE', { amount: plan.warnings?.length ?? 0 })}
              </p>
              <ul className="mt-2 space-y-1">
                {(plan.warnings ?? []).map((warning) => (
                  <li
                    key={warning}
                    className="text-xs"
                    style={{ color: 'var(--tier-warning-ink)' }}
                  >
                    {warning}
                  </li>
                ))}
              </ul>
            </section>
          )}

          {(plan.modelRequirements?.length ?? 0) > 0 && (
            <section
              className={`${surfaceClasses('raised')} p-4`}
              aria-labelledby="import-plan-models"
              data-testid="import-plan-models"
            >
              <p id="import-plan-models" className="text-text text-sm font-medium">
                {t('templates:IMPORT_PAGE.MODELS_TITLE')}
              </p>
              <p className="text-text-secondary mt-1 text-xs">
                {t('templates:IMPORT_PAGE.MODELS_NOTE')}
              </p>
              {(plan.modelBlockers?.length ?? 0) > 0 && (
                <p
                  className="mt-1 text-xs font-medium"
                  style={{ color: 'var(--tier-warning-ink)' }}
                  data-testid="import-plan-models-blocked"
                >
                  {t('templates:IMPORT_PAGE.MODELS_BLOCKED')}
                </p>
              )}
              <ul className="mt-2 space-y-1">
                {(plan.modelRequirements ?? []).map((req) => (
                  <li
                    key={req.modelId}
                    className="text-xs"
                    style={
                      BLOCKING_MODEL_STATUSES.has(req.status)
                        ? { color: 'var(--tier-warning-ink)' }
                        : undefined
                    }
                  >
                    <span className="font-mono">{req.modelId}</span> {req.versionRange}:{' '}
                    {t(`templates:IMPORT_PAGE.MODEL_${req.status.toUpperCase()}`, {
                      version: req.installedVersion ?? '',
                    })}
                    {(req.requiredBy?.length ?? 0) > 0 && (
                      <span className="text-text-secondary">
                        {' · '}
                        {t('templates:IMPORT_PAGE.MODEL_REQUIRED_BY', {
                          resources: (req.requiredBy ?? []).join(', '),
                        })}
                      </span>
                    )}
                  </li>
                ))}
              </ul>
            </section>
          )}

          {(envelope.bindingRequirements?.length ?? 0) > 0 && (
            <section className={`${surfaceClasses('raised')} p-4`}>
              <p className="text-text text-sm font-medium">
                {t('templates:IMPORT_PAGE.BINDINGS_TITLE', {
                  amount: envelope.bindingRequirements.length,
                })}
              </p>
              <p className="text-text-secondary mt-1 text-sm">
                {t('templates:IMPORT_PAGE.BINDINGS_BODY')}
              </p>
              <ul className="mt-2 space-y-1">
                {envelope.bindingRequirements.map((requirement) => (
                  <li
                    key={`${requirement.logicalNodeRef}::${requirement.ref}`}
                    className="text-text-secondary text-xs"
                  >
                    <span className="font-mono">{requirement.logicalNodeRef}</span>
                    {' · '}
                    {requirement.provider}
                    {requirement.resolved && (
                      <span className="ml-1">{t('templates:IMPORT_PAGE.BINDING_RESOLVED')}</span>
                    )}
                  </li>
                ))}
              </ul>
            </section>
          )}

          {plan.wouldPark && (
            <p className="text-sm" style={{ color: 'var(--tier-warning-ink)' }}>
              {t('templates:IMPORT_PAGE.WILL_PARK')}
            </p>
          )}

          <div className="flex items-center gap-3">
            {/* Withheld when blocked: the banner above already explains why, and a
                disabled button beside an explanation is a second, mute copy. */}
            {/* Also withheld when a shared resource blocks the install: the panel above
                names the blocker and the release that clears it, and the server would
                refuse the submit with TEMPLATE-033 anyway. */}
            {envelope.eligibility?.importable !== false &&
              envelope.installation?.executable !== false && (
                <Button variant="primary" isDisabled={submit.isPending} onPress={onSubmit}>
                  {submit.isPending
                    ? t('templates:IMPORT_PAGE.SUBMITTING')
                    : t('templates:IMPORT_PAGE.SUBMIT')}
                </Button>
              )}
            <Button
              variant="secondary"
              onPress={() =>
                void navigate({
                  to: '/workflows/templates/$entryId' as string,
                  params: { entryId } as Record<string, string>,
                  search: { plane } as Record<string, string>,
                })
              }
            >
              {t('common:ACTIONS.CANCEL')}
            </Button>
          </div>

          {submit.isError && (
            <p role="alert" className="text-sm" style={{ color: 'var(--tier-danger-ink)' }}>
              {t('templates:IMPORT_PAGE.SUBMIT_FAILED')}
            </p>
          )}
        </>
      )}
    </div>
  );
}

// Variable inputs

/** Drop unsupplied entries so server-side defaults keep applying. */
function supplied(values: SuppliedVariables): SuppliedVariables {
  return Object.fromEntries(
    Object.entries(values).filter(([, value]) => value !== undefined && value !== '')
  );
}

interface VariableFieldProps {
  variable: PlannedVariableWire;
  missing: boolean;
  value: unknown;
  onChange: (value: unknown) => void;
}

/**
 * One declared variable, rendered by its declared type.
 *
 * The coercion is the declaration's, not the input's: a `number` variable is
 * supplied as a number because substitution preserves the supplied type
 * and the string `"3"` in a numeric field fails the destination's own
 * schema. Enum declarations render as a Select populated from the declaration —
 * never free text against a closed set.
 */
function VariableField({ variable, missing, value, onChange }: VariableFieldProps) {
  const { t } = useI18n('templates');
  const label = variable.name; // a user-authored key — verbatim, never prettified

  const requiredHint = variable.required
    ? t('templates:DETAIL.REQUIRED')
    : t('templates:DETAIL.OPTIONAL');
  const description = [variable.description, missing ? t('templates:IMPORT_PAGE.MISSING') : null]
    .filter(Boolean)
    .join(' — ');

  if (variable.enum && variable.enum.length > 0) {
    const items = variable.enum.map((option, index) => ({
      id: String(index),
      label: String(option),
    }));
    const selectedIndex = variable.enum.findIndex((option) => option === value);
    return (
      <div>
        <Select<(typeof items)[number]>
          label={`${label} (${requiredHint})`}
          items={items}
          selectedKey={selectedIndex >= 0 ? String(selectedIndex) : null}
          onSelectionChange={(key) => onChange(variable.enum?.[Number(key)])}
        >
          {(item) => (
            <SelectItem id={item.id}>
              <span className="font-mono text-xs">{item.label}</span>
            </SelectItem>
          )}
        </Select>
        <FieldNote note={description} />
        <VariableScope variable={variable} />
      </div>
    );
  }

  if (variable.type === 'json' || variable.type === 'object' || variable.type === 'array') {
    return (
      <JsonVariableField
        variable={variable}
        label={`${label} (${requiredHint})`}
        description={description}
        value={value}
        onChange={onChange}
      />
    );
  }

  if (variable.type === 'boolean') {
    // An untouched switch supplies nothing and the server applies the declared
    // default, so the switch must SHOW that default. Reading only the
    // supplied value rendered a `default: true` variable as off while the import
    // turned it on. The default is shown, not committed — same rule as the JSON
    // field — so a republished default still reaches anyone who left it alone.
    const isSelected =
      value === undefined
        ? variable.hasDefault === true && variable.default === true
        : value === true;
    return (
      <div>
        <Switch isSelected={isSelected} onChange={(next) => onChange(next)}>
          <span className="font-mono text-xs">{label}</span>
        </Switch>
        <FieldNote note={description} />
        <VariableScope variable={variable} />
      </div>
    );
  }

  return (
    <div>
      <Input
        label={`${label} (${requiredHint})`}
        value={value === undefined || value === null ? '' : String(value)}
        onChange={(text) => {
          if (variable.type === 'number') {
            const parsed = Number(text);
            onChange(text === '' ? '' : Number.isNaN(parsed) ? text : parsed);
            return;
          }
          onChange(text);
        }}
        placeholder={
          variable.hasDefault && variable.default !== undefined && variable.default !== null
            ? t('templates:IMPORT_PAGE.DEFAULT_PLACEHOLDER', { value: String(variable.default) })
            : undefined
        }
      />
      <FieldNote note={description} />
      <VariableScope variable={variable} />
    </div>
  );
}

/**
 * A structurally-typed variable, edited as JSON and supplied as a parsed value.
 *
 * Without this branch such a variable fell through to the plain text field and was
 * submitted as a **string**. Substitution preserves the supplied type, so a
 * whole-value reference like `"input_template": "${external_input_template}"` would
 * land a string in a resource body whose destination declares an object — the node's
 * `config_schema` in the case this was built for. The failure surfaces at the
 * destination, far from the field that caused it.
 *
 * It spans the grid because two columns is too narrow for a JSON document, and the
 * grid is otherwise the right layout for the scalar fields beside it.
 */
function JsonVariableField({
  variable,
  label,
  description,
  value,
  onChange,
}: {
  variable: PlannedVariableWire;
  label: string;
  description: string;
  value: unknown;
  onChange: (value: unknown) => void;
}) {
  const { t } = useI18n('templates');
  const [parseError, setParseError] = useState<string | null>(null);

  return (
    <div className="sm:col-span-2">
      <p className="text-text mb-1 text-sm font-medium">{label}</p>
      {/*
        Seeded from the declared default when nothing is supplied yet — and NOT
        committed, so the variable stays unsupplied and the server applies that same
        default. The outcome is therefore identical to an empty editor, while
        the author gets the shape to edit instead of a blank box. The scalar fields
        beside it show their default as a placeholder for the same reason; a JSON
        document has no placeholder, and authoring one from scratch is a different
        proposition from typing a string.
      */}
      <JsonEditor
        value={value === undefined ? variable.default : value}
        onChange={onChange}
        onParseErrorChange={setParseError}
        ariaLabel={label}
        height={200}
      />
      {parseError ? (
        <p className="text-danger mt-1 text-xs">
          {t('templates:IMPORT_PAGE.INVALID_JSON')}
          {': '}
          {parseError}
        </p>
      ) : (
        <FieldNote note={description} />
      )}
      <VariableScope variable={variable} />
    </div>
  );
}

/** The declaration's description and the missing marker, beneath the control. */
function FieldNote({ note }: { note: string }) {
  if (!note) return null;
  return <p className="text-text-secondary mt-1 text-xs">{note}</p>;
}

/**
 * What a variable actually affects: which resources declared it, and which surface the
 * value is substituted into.
 *
 * Both come from the plan and neither was rendered. On a package they are the difference
 * between a name and a decision — a package's variable surface is the *union* over its
 * resources, so `pipeline_name` may belong to one of six resources or to all of them,
 * and `display_name` substitution changes what the resource is *called* rather than what
 * it contains.
 */
function VariableScope({ variable }: { variable: PlannedVariableWire }) {
  const { t } = useI18n('templates');
  const declaredBy = variable.declaredBy ?? [];
  // `body` is the default and the overwhelming majority, so saying so on every field
  // would be noise that buries the one field where it differs.
  const showSurface = Boolean(variable.substituteInto && variable.substituteInto !== 'body');

  if (declaredBy.length === 0 && !showSurface) return null;

  return (
    <p className="text-text-secondary mt-1 text-[11px]">
      {declaredBy.length > 0 && (
        <span>{t('templates:IMPORT_PAGE.DECLARED_BY', { resources: declaredBy.join(', ') })}</span>
      )}
      {declaredBy.length > 0 && showSurface ? ' · ' : ''}
      {showSurface && <span>{t('templates:IMPORT_PAGE.SUBSTITUTES_INTO_NAME')}</span>}
    </p>
  );
}
