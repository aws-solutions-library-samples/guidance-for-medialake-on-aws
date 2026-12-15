/**
 * The Self-hosted tab.
 *
 * Two sections:
 * - **Installed**: every self-hosted installation with its version, status and trust, and its
 *   actions: upgrade (when the catalog pins a newer reviewed commit), delete an old version,
 *   and uninstall. Each mutation asks first.
 * - **Hugging Face catalog**: the reviewed import entries, filterable by trust, each with an
 *   Install action. "Import from Hugging Face" (any repository, marked unreviewed) appears only
 *   when the deployment enabled admin import.
 *
 * Installing never happens on one click: Install runs a preflight on the server, the dialog
 * shows its vetting result (each refusal with its rule, or the fit), and only "Install" in that
 * confirmation, showing instance type, cost basis, trust and license, starts it.
 */

import { useEffect, useMemo, useRef, useState } from 'react';
import {
  Badge,
  Button,
  Dialog,
  Input,
  Segment,
  SegmentedGroup,
  Spinner,
  Surface,
} from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { toast } from '@/shared/toast';
import type { ApiError } from '@/shared/api';
import {
  useDeleteRuntimeVersion,
  useHubCatalog,
  useCommitHubPreview,
  useCreateHubPreview,
  useHubPreflight,
  useRuntimeInstallations,
  useStartHubPreflight,
  useUninstallRuntimeModel,
} from '../api';
import type {
  HubCatalogEntry,
  HubPreflight,
  HubPreflightInput,
  PlacementPreview,
  RuntimeInstallation,
} from '../types';
import { HuggingFaceTrustBadge } from './HuggingFaceProviderCard';
import { LicenseLabel } from './LicenseLabel';
import { PackageModels } from './PackageModels';
import { RuntimePlacement } from './RuntimePlacement';

const REPO_ID = /^[A-Za-z0-9][\w.-]*\/[\w.-]+$/;
const COMMIT = /^[0-9a-f]{40}$/;
/** The import profiles; the server checks the repository fits the chosen one. */
const IMPORT_PROFILES = [
  'diffusers-async',
  'diffusers-video-async',
  'tei-async',
  'onnx-asr-lambda',
  'onnx-vision-lambda',
  'vllm-async',
  'sam-async',
  'seedvr-async',
] as const;

type TrustFilter = 'all' | 'tested' | 'reviewed';

/** Sizes in the active language: "33.7 GB" in English, "33,7 Go" in French. */
function useFormatBytes(): (bytes: number) => string {
  const { t, currentLanguage } = useI18n('workflows');
  return (bytes: number) => {
    const n = (value: number, digits: number) =>
      new Intl.NumberFormat(currentLanguage, {
        minimumFractionDigits: digits,
        maximumFractionDigits: digits,
      }).format(value);
    if (bytes >= 1e9) return t('AI_MODELS.SELF_HOSTED.SIZE_GB', { size: n(bytes / 1e9, 1) });
    if (bytes >= 1e6) return t('AI_MODELS.SELF_HOSTED.SIZE_MB', { size: n(bytes / 1e6, 0) });
    return t('AI_MODELS.SELF_HOSTED.SIZE_B', { size: n(bytes, 0) });
  };
}

const short = (commit: string) => (COMMIT.test(commit) ? commit.slice(0, 10) : commit);

function errorMessage(err: unknown, fallback: string): string {
  const e = err as ApiError & { code?: string };
  return e?.message || e?.code || fallback;
}

const statusVariant = (s: string): 'success' | 'warning' | 'danger' | 'default' =>
  s === 'ready'
    ? 'success'
    : s === 'failed' || s === 'unavailable'
      ? 'danger'
      : s === 'removed'
        ? 'default'
        : 'warning';

/** The translated label for an installation status (`ready`, `installing`, …). */
const statusLabel = (t: (k: string, o?: Record<string, unknown>) => string, status: string) =>
  t(`AI_MODELS.SELF_HOSTED.STATUS_${status.toUpperCase().replace(/[^A-Z]/g, '_')}`, {
    defaultValue: status.charAt(0).toUpperCase() + status.slice(1).replace(/_/g, ' '),
  });

/**
 * Where a catalog entry runs, in words: "AWS Lambda" for a Lambda profile, else the instance
 * type, marked when the home region does not offer it.
 */
function runtimeLabel(
  t: (k: string, o?: Record<string, unknown>) => string,
  e: HubCatalogEntry
): string {
  if (e.serving?.kind === 'lambda') return t('AI_MODELS.SELF_HOSTED.RUNS_ON_LAMBDA_SHORT');
  if (!e.instanceType) return t(`AI_MODELS.SELF_HOSTED.PROFILE_${profileKey(e.profile)}`);
  return e.instanceOffered === false
    ? t('AI_MODELS.SELF_HOSTED.INSTANCE_NOT_OFFERED', { instance: e.instanceType })
    : e.instanceType;
}

const profileKey = (id: string) => id.toUpperCase().replace(/-/g, '_');

// ─── The flow: preflight → confirmation → install or upgrade ──────────────

interface Flow {
  input: HubPreflightInput;
  /** Set for an upgrade: the installation it moves. */
  installationId?: string;
  entry?: HubCatalogEntry;
}

function ConfirmDialog({ flow, onClose }: { flow: Flow; onClose: () => void }) {
  const { t } = useI18n('workflows');
  const formatBytes = useFormatBytes();
  const start = useStartHubPreflight();
  const [preflightId, setPreflightId] = useState<string | null>(null);
  const preflight = useHubPreflight(preflightId);
  const createPreview = useCreateHubPreview();
  const commit = useCommitHubPreview();
  const [preview, setPreview] = useState<PlacementPreview | null>(null);
  // The catalog names an instance the home region offers (it replaces a fitted instance the
  // region lacks); a larger one is chosen below when the preview still refuses.
  const [instanceType, setInstanceType] = useState<string | undefined>(
    flow.entry?.serving?.kind !== 'lambda' && flow.entry?.instanceOffered
      ? flow.entry.instanceType
      : undefined
  );
  const isUpgrade = flow.input.operation === 'upgrade';

  // One preflight per dialog: the ref holds across StrictMode's double effect.
  const asked = useRef(false);
  const { mutate } = start;
  useEffect(() => {
    if (asked.current) return;
    asked.current = true;
    mutate(flow.input, { onSuccess: (pf) => setPreflightId(pf.preflightId) });
  }, [mutate, flow.input]);

  const p: HubPreflight | undefined = preflight.data;
  const running = !p || p.status === 'running';

  // Once vetting passes, ask the server what would run and what it costs. A preview
  // writes nothing that installs; it expires unused if the admin cancels.
  const previewed = useRef(false);
  const { mutate: makePreview } = createPreview;
  useEffect(() => {
    if (p?.status !== 'passed' || previewed.current) return;
    previewed.current = true;
    makePreview(
      { preflight: p, installationId: flow.installationId, instanceType },
      { onSuccess: (pv) => setPreview(pv) }
    );
  }, [p, makePreview, flow.installationId, instanceType]);

  const chooseInstance = (choice: string) => {
    setPreview(null);
    previewed.current = false;
    setInstanceType(choice);
  };

  const estimates = preview?.members?.[0]?.estimates ?? preview?.estimates;
  const refusal =
    preview && preview.status !== 'applicable'
      ? (preview.refusal ?? {
          code: preview.members?.[0]?.refusalCode ?? 'REFUSED',
          message: preview.members?.[0]?.message ?? '',
        })
      : null;

  const confirm = () => {
    if (!p || !preview) return;
    commit.mutate(
      { preview, preflight: p, installationId: flow.installationId, instanceType },
      {
        onSuccess: () => {
          toast.success(
            t(
              isUpgrade
                ? 'AI_MODELS.SELF_HOSTED.UPGRADE_STARTED'
                : 'AI_MODELS.SELF_HOSTED.INSTALL_STARTED'
            )
          );
          onClose();
        },
        onError: (err: unknown) => toast.error(errorMessage(err, t('common:ERRORS.GENERIC'))),
      }
    );
  };

  const trust = p?.adminImport ? 'unreviewed' : (flow.entry?.trust ?? undefined);
  const serving = p?.serving ?? flow.entry?.serving;
  const isLambda = serving?.kind === 'lambda';

  return (
    <Dialog
      isOpen
      onClose={onClose}
      size="md"
      aria-label={t(
        isUpgrade ? 'AI_MODELS.SELF_HOSTED.UPGRADE_TITLE' : 'AI_MODELS.SELF_HOSTED.INSTALL_TITLE',
        { repo: flow.input.source.repo }
      )}
    >
      <div className="space-y-4" data-testid="self-hosted-confirm">
        <h2 className="text-lg font-semibold text-[var(--color-text)]">
          {t(
            isUpgrade
              ? 'AI_MODELS.SELF_HOSTED.UPGRADE_TITLE'
              : 'AI_MODELS.SELF_HOSTED.INSTALL_TITLE',
            {
              repo: flow.input.source.repo,
            }
          )}
        </h2>
        {start.isError && (
          <p className="text-sm text-danger" role="alert">
            {errorMessage(start.error, t('common:ERRORS.GENERIC'))}
          </p>
        )}
        {!start.isError && running && (
          <div className="flex items-center gap-2 text-sm text-[var(--color-text-secondary)]">
            <Spinner size="sm" /> {t('AI_MODELS.SELF_HOSTED.VETTING')}
          </div>
        )}
        {p && p.status === 'refused' && (
          <div className="space-y-2" data-testid="self-hosted-refusals">
            <p className="text-sm font-medium text-danger">{t('AI_MODELS.SELF_HOSTED.REFUSED')}</p>
            <ul className="space-y-2">
              {(p.result.refusals ?? []).map((r, i) => (
                <li key={`${r.code}-${i}`} className="rounded border border-danger/30 p-2 text-sm">
                  <div className="flex items-center gap-2">
                    <Badge variant="danger">{r.code}</Badge>
                    <span className="text-xs text-[var(--color-text-secondary)]">
                      {t('AI_MODELS.SELF_HOSTED.RULE', { rule: r.rule })}
                    </span>
                  </div>
                  <p className="mt-1">{r.message}</p>
                  {r.help?.steps && (
                    <ol className="mt-1 list-decimal pl-5 text-xs">
                      {r.help.steps.map((s) => (
                        <li key={s}>{s}</li>
                      ))}
                    </ol>
                  )}
                  {r.help?.modelUrl && (
                    <a
                      className="text-xs underline"
                      href={r.help.modelUrl}
                      target="_blank"
                      rel="noreferrer noopener"
                    >
                      {r.help.modelUrl}
                    </a>
                  )}
                </li>
              ))}
            </ul>
          </div>
        )}
        {p && (p.status === 'failed' || p.status === 'expired' || p.status === 'consumed') && (
          <p className="text-sm text-danger" role="alert">
            {t('AI_MODELS.SELF_HOSTED.PREFLIGHT_ENDED', { status: p.status })}
          </p>
        )}
        {p && p.status === 'passed' && (
          <dl
            className="grid grid-cols-[auto,1fr] gap-x-4 gap-y-1 text-sm"
            data-testid="self-hosted-facts"
          >
            <dt className="text-[var(--color-text-secondary)]">
              {t('AI_MODELS.SELF_HOSTED.COMMIT')}
            </dt>
            <dd className="font-mono text-xs">{p.revision}</dd>
            <dt className="text-[var(--color-text-secondary)]">
              {t('AI_MODELS.SELF_HOSTED.TRUST')}
            </dt>
            <dd>
              <HuggingFaceTrustBadge trust={trust} />
            </dd>
            <dt className="text-[var(--color-text-secondary)]">
              {t('AI_MODELS.SELF_HOSTED.LICENSE')}
            </dt>
            <dd>
              {(p.result.license ?? flow.entry?.license) ? (
                <LicenseLabel
                  license={(p.result.license ?? flow.entry?.license) as string}
                  info={flow.entry?.licenseInfo}
                />
              ) : (
                '—'
              )}
            </dd>
            {isLambda ? (
              <>
                <dt className="text-[var(--color-text-secondary)]">
                  {t('AI_MODELS.SELF_HOSTED.RUNS_ON')}
                </dt>
                <dd data-testid="self-hosted-instance">
                  {t('AI_MODELS.SELF_HOSTED.RUNS_ON_LAMBDA', {
                    memory: serving?.memoryMb ?? '—',
                    timeout: serving?.timeoutSeconds ?? '—',
                  })}
                </dd>
                <dt className="text-[var(--color-text-secondary)]">
                  {t('AI_MODELS.SELF_HOSTED.COST_BASIS')}
                </dt>
                <dd data-testid="self-hosted-rate">
                  {t('AI_MODELS.SELF_HOSTED.COST_BASIS_INVOCATION')}
                </dd>
              </>
            ) : (
              <>
                <dt className="text-[var(--color-text-secondary)]">
                  {t('AI_MODELS.SELF_HOSTED.INSTANCE')}
                </dt>
                <dd data-testid="self-hosted-instance">
                  {estimates?.instanceType ??
                    instanceType ??
                    p.result.fit?.instanceType ??
                    flow.entry?.instanceType ??
                    '—'}
                </dd>
                <dt className="text-[var(--color-text-secondary)]">
                  {t('AI_MODELS.SELF_HOSTED.HOURLY_RATE')}
                </dt>
                <dd data-testid="self-hosted-rate">
                  {!preview && !createPreview.isError ? (
                    <Spinner size="sm" />
                  ) : typeof estimates?.runtimePerHourUsd === 'number' ? (
                    t('AI_MODELS.SELF_HOSTED.HOURLY_RATE_VALUE', {
                      rate: estimates.runtimePerHourUsd.toFixed(2),
                    })
                  ) : (
                    t('AI_MODELS.SELF_HOSTED.UNPRICED')
                  )}
                </dd>
                <dt className="text-[var(--color-text-secondary)]">
                  {t('AI_MODELS.SELF_HOSTED.COST_BASIS')}
                </dt>
                <dd>{t('AI_MODELS.SELF_HOSTED.COST_BASIS_INSTANCE_HOUR')}</dd>
              </>
            )}
            {p.result.fit && (
              <>
                <dt className="text-[var(--color-text-secondary)]">
                  {t(isLambda ? 'AI_MODELS.SELF_HOSTED.FIT_MEMORY' : 'AI_MODELS.SELF_HOSTED.FIT')}
                </dt>
                <dd>
                  {t('AI_MODELS.SELF_HOSTED.FIT_VALUE', {
                    weights: formatBytes(p.result.fit.weightBytes),
                    headroom: formatBytes(p.result.fit.headroomBytes),
                    limit: formatBytes(p.result.fit.limitBytes),
                  })}
                </dd>
              </>
            )}
            <dt className="text-[var(--color-text-secondary)]">
              {t('AI_MODELS.SELF_HOSTED.VETTING_RESULT')}
            </dt>
            <dd className="text-success">{t('AI_MODELS.SELF_HOSTED.PASSED')}</dd>
          </dl>
        )}
        {refusal && (
          <p className="text-sm text-danger" role="alert" data-testid="self-hosted-preview-refused">
            <Badge variant="danger">{refusal.code}</Badge> {refusal.message}
          </p>
        )}
        {refusal?.code === 'INSTANCE_TYPE_UNAVAILABLE' && !isUpgrade && (
          <div className="space-y-2" data-testid="self-hosted-larger-instances">
            <p className="text-sm">{t('AI_MODELS.SELF_HOSTED.LARGER_INSTANCE')}</p>
            <div className="flex flex-wrap gap-2">
              {(flow.entry?.instanceChoices ?? [])
                .filter(
                  (c) =>
                    c !==
                      (estimates?.instanceType ??
                        p?.result.fit?.instanceType ??
                        flow.entry?.instanceType) && c !== instanceType
                )
                .map((c) => (
                  <Button key={c} size="sm" variant="secondary" onPress={() => chooseInstance(c)}>
                    {t('AI_MODELS.SELF_HOSTED.USE_INSTANCE', { instance: c })}
                  </Button>
                ))}
            </div>
          </div>
        )}
        {createPreview.isError && (
          <p className="text-sm text-danger" role="alert">
            {errorMessage(createPreview.error, t('common:ERRORS.GENERIC'))}
          </p>
        )}
        {p?.adminImport && p.status === 'passed' && (
          <p className="text-sm text-warning" data-testid="self-hosted-unreviewed-warning">
            {t('AI_MODELS.SELF_HOSTED.UNREVIEWED_WARNING')}
          </p>
        )}
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onPress={onClose}>
            {t('common:ACTIONS.CANCEL')}
          </Button>
          <Button
            variant="primary"
            isDisabled={p?.status !== 'passed' || preview?.status !== 'applicable'}
            isPending={commit.isPending}
            onPress={confirm}
          >
            {t(isUpgrade ? 'AI_MODELS.SELF_HOSTED.UPGRADE' : 'AI_MODELS.SELF_HOSTED.INSTALL')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}

function ImportDialog({
  onStart,
  onClose,
}: {
  onStart: (flow: Flow) => void;
  onClose: () => void;
}) {
  const { t } = useI18n('workflows');
  const [repo, setRepo] = useState('');
  const [revision, setRevision] = useState('');
  const [profile, setProfile] = useState<string>(IMPORT_PROFILES[0]);
  const valid = REPO_ID.test(repo.trim()) && COMMIT.test(revision.trim());
  return (
    <Dialog isOpen onClose={onClose} size="sm" aria-label={t('AI_MODELS.SELF_HOSTED.IMPORT_TITLE')}>
      <div className="space-y-4" data-testid="self-hosted-import">
        <h2 className="text-lg font-semibold text-[var(--color-text)]">
          {t('AI_MODELS.SELF_HOSTED.IMPORT_TITLE')}
        </h2>
        <p className="text-sm text-[var(--color-text-secondary)]">
          {t('AI_MODELS.SELF_HOSTED.IMPORT_DESC')}
        </p>
        <Input
          label={t('AI_MODELS.SELF_HOSTED.REPO')}
          placeholder="owner/model"
          value={repo}
          onChange={setRepo}
        />
        <Input
          label={t('AI_MODELS.SELF_HOSTED.COMMIT')}
          placeholder="0123abcd…"
          value={revision}
          onChange={setRevision}
        />
        <label className="flex flex-col gap-1 text-sm text-[var(--color-text)]">
          {t('AI_MODELS.SELF_HOSTED.PROFILE')}
          <select
            className="rounded border border-[var(--color-border)] bg-transparent p-1 text-sm"
            value={profile}
            onChange={(e) => setProfile(e.target.value)}
            data-testid="self-hosted-import-profile"
          >
            {IMPORT_PROFILES.map((id) => (
              <option key={id} value={id}>
                {t(`AI_MODELS.SELF_HOSTED.PROFILE_${id.toUpperCase().replace(/-/g, '_')}`)}
              </option>
            ))}
          </select>
        </label>
        <p className="text-xs text-[var(--color-text-secondary)]">
          {t('AI_MODELS.SELF_HOSTED.COMMIT_HELP')}
        </p>
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onPress={onClose}>
            {t('common:ACTIONS.CANCEL')}
          </Button>
          <Button
            variant="primary"
            isDisabled={!valid}
            onPress={() =>
              onStart({
                input: {
                  operation: 'install',
                  source: {
                    type: 'huggingface',
                    repo: repo.trim(),
                    revision: revision.trim(),
                    // The server checks the repository fits the chosen profile.
                    profile,
                  },
                },
              })
            }
          >
            {t('AI_MODELS.SELF_HOSTED.VET')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}

// ─── Sections ──────────────────────────────────────────────────────────────

function repoOf(i: RuntimeInstallation): string | null {
  const m = /^hf:([^#]+)#/.exec(i.sourceKey);
  return m ? m[1]! : null;
}

function InstalledSection({
  catalog,
  onUpgrade,
}: {
  catalog: HubCatalogEntry[];
  onUpgrade: (flow: Flow) => void;
}) {
  const { t } = useI18n('workflows');
  const { data, isLoading, error } = useRuntimeInstallations();
  const uninstall = useUninstallRuntimeModel();
  const deleteVersion = useDeleteRuntimeVersion();
  const [open, setOpen] = useState<string | null>(null);
  const submitting = useRef(false);
  const [confirm, setConfirm] = useState<
    | { kind: 'uninstall'; i: RuntimeInstallation }
    | { kind: 'version'; i: RuntimeInstallation; version: string }
    | null
  >(null);

  if (isLoading) return <Spinner />;
  if (error) return <p className="text-sm text-danger">{t('common:ERRORS.LOAD_FAILED')}</p>;
  // The platform's own models (the search intent router) are not a person's to manage.
  const items = (data ?? []).filter((i) => i.status !== 'removed' && !i.platformManaged);
  const run = () => {
    // A double click fires twice before the pending state re-renders the button disabled;
    // the ref stops the second request (it raced the first and answered 409).
    if (!confirm || submitting.current) return;
    submitting.current = true;
    const release = () => {
      submitting.current = false;
    };
    const opts = {
      onSuccess: () => {
        release();
        toast.success(t('AI_MODELS.SELF_HOSTED.REQUEST_ACCEPTED'));
        setConfirm(null);
      },
      onError: (err: unknown) => {
        release();
        toast.error(errorMessage(err, t('common:ERRORS.GENERIC')));
      },
    };
    if (confirm.kind === 'uninstall') uninstall.mutate(confirm.i.installationId, opts);
    else
      deleteVersion.mutate(
        { installationId: confirm.i.installationId, version: confirm.version },
        opts
      );
  };

  return (
    <section className="space-y-2" data-testid="self-hosted-installed">
      <h3 className="text-sm font-semibold">{t('AI_MODELS.SELF_HOSTED.INSTALLED')}</h3>
      {items.length === 0 && (
        <p className="text-sm text-[var(--color-text-secondary)]">
          {t('AI_MODELS.SELF_HOSTED.NONE_INSTALLED')}
        </p>
      )}
      <ul className="divide-y divide-[var(--color-border)]">
        {items.map((i) => {
          const repo = repoOf(i);
          const entry = repo
            ? catalog.find((e) => e.repo === repo && e.variant === i.variant)
            : undefined;
          const current = i.versions.find((v) => v.version === i.desiredVersion);
          const older = i.versions.filter(
            (v) => v.version !== i.desiredVersion && v.status === 'available'
          );
          return (
            <li
              key={i.installationId}
              className="flex flex-wrap items-center gap-3 py-2"
              data-testid="self-hosted-row"
            >
              <div className="min-w-0 flex-1">
                <div className="truncate text-sm font-medium">{repo ?? i.displaySlug}</div>
                <div className="font-mono text-xs text-[var(--color-text-secondary)]">
                  {i.providerModelId} · {short(i.desiredVersion)}
                </div>
              </div>
              <HuggingFaceTrustBadge trust={current?.trust} />
              <Badge variant={statusVariant(i.status)}>{statusLabel(t, i.status)}</Badge>
              {entry?.installation?.upgradeAvailable && (
                <Button
                  size="sm"
                  variant="secondary"
                  onPress={() =>
                    onUpgrade({
                      installationId: i.installationId,
                      entry,
                      input: {
                        operation: 'upgrade',
                        installationId: i.installationId,
                        source: { type: 'huggingface', repo: entry.repo, variant: entry.variant },
                      },
                    })
                  }
                >
                  {t('AI_MODELS.SELF_HOSTED.UPGRADE_AVAILABLE', { commit: short(entry.revision) })}
                </Button>
              )}
              {older.map((v) => (
                <Button
                  key={v.version}
                  size="sm"
                  variant="ghost"
                  onPress={() => setConfirm({ kind: 'version', i, version: v.version })}
                >
                  {t('AI_MODELS.SELF_HOSTED.DELETE_VERSION', { version: short(v.version) })}
                </Button>
              ))}
              <Button
                size="sm"
                variant="ghost"
                onPress={() => setOpen(open === i.installationId ? null : i.installationId)}
                data-testid="self-hosted-placement-toggle"
              >
                {t('AI_MODELS.PLACEMENT.TOGGLE', {
                  count: i.deployments.filter((d) => d.status !== 'removed').length,
                })}
              </Button>
              <Button
                size="sm"
                variant="danger"
                onPress={() => setConfirm({ kind: 'uninstall', i })}
              >
                {t('AI_MODELS.SELF_HOSTED.UNINSTALL')}
              </Button>
              {open === i.installationId && (
                <div className="basis-full">
                  <RuntimePlacement installation={i} />
                </div>
              )}
            </li>
          );
        })}
      </ul>
      <Dialog
        isOpen={confirm !== null}
        onClose={() => setConfirm(null)}
        size="sm"
        aria-label={
          confirm?.kind === 'version'
            ? t('AI_MODELS.SELF_HOSTED.DELETE_VERSION_TITLE', { version: short(confirm.version) })
            : t('AI_MODELS.SELF_HOSTED.UNINSTALL_TITLE', {
                name: confirm ? (repoOf(confirm.i) ?? confirm.i.displaySlug) : '',
              })
        }
      >
        {confirm && (
          <div className="space-y-4" data-testid="self-hosted-confirm-delete">
            <h2 className="text-lg font-semibold">
              {confirm.kind === 'uninstall'
                ? t('AI_MODELS.SELF_HOSTED.UNINSTALL_TITLE', {
                    name: repoOf(confirm.i) ?? confirm.i.displaySlug,
                  })
                : t('AI_MODELS.SELF_HOSTED.DELETE_VERSION_TITLE', {
                    version: short(confirm.version),
                  })}
            </h2>
            <p className="text-sm text-[var(--color-text-secondary)]">
              {t(
                confirm.kind === 'uninstall'
                  ? 'AI_MODELS.SELF_HOSTED.UNINSTALL_DESC'
                  : 'AI_MODELS.SELF_HOSTED.DELETE_VERSION_DESC'
              )}
            </p>
            <div className="flex justify-end gap-2">
              <Button variant="ghost" onPress={() => setConfirm(null)}>
                {t('common:ACTIONS.CANCEL')}
              </Button>
              <Button
                variant="danger"
                onPress={run}
                isPending={uninstall.isPending || deleteVersion.isPending}
                isDisabled={uninstall.isPending || deleteVersion.isPending}
              >
                {confirm.kind === 'uninstall'
                  ? t('AI_MODELS.SELF_HOSTED.UNINSTALL')
                  : t('AI_MODELS.SELF_HOSTED.DELETE_VERSION_CONFIRM')}
              </Button>
            </div>
          </div>
        )}
      </Dialog>
    </section>
  );
}

function CatalogSection({
  items,
  adminImportEnabled,
  onInstall,
  onImport,
}: {
  items: HubCatalogEntry[];
  adminImportEnabled: boolean;
  onInstall: (flow: Flow) => void;
  onImport: () => void;
}) {
  const { t } = useI18n('workflows');
  const [filter, setFilter] = useState<TrustFilter>('all');
  const formatBytes = useFormatBytes();
  const shown = useMemo(
    () => items.filter((e) => filter === 'all' || e.trust === filter),
    [items, filter]
  );
  return (
    <section className="space-y-2" data-testid="self-hosted-catalog">
      <div className="flex flex-wrap items-center gap-3">
        <h3 className="text-sm font-semibold">{t('AI_MODELS.SELF_HOSTED.CATALOG')}</h3>
        <SegmentedGroup
          aria-label={t('AI_MODELS.SELF_HOSTED.TRUST_FILTER')}
          value={filter}
          onChange={(v) => setFilter(v as TrustFilter)}
        >
          {(['all', 'tested', 'reviewed'] as const).map((f) => (
            <Segment
              key={f}
              value={f}
              data-testid={`self-hosted-filter-${f}`}
              className="h-7 px-3 text-xs"
            >
              {t(`AI_MODELS.SELF_HOSTED.FILTER_${f.toUpperCase()}`)}
            </Segment>
          ))}
        </SegmentedGroup>
        <div className="flex-1" />
        {adminImportEnabled && (
          <Button size="sm" variant="secondary" onPress={onImport}>
            {t('AI_MODELS.SELF_HOSTED.IMPORT')}
          </Button>
        )}
      </div>
      {shown.length === 0 && (
        <p className="text-sm text-[var(--color-text-secondary)]">
          {t('AI_MODELS.SELF_HOSTED.NONE_IN_CATALOG')}
        </p>
      )}
      <ul className="divide-y divide-[var(--color-border)]">
        {shown.map((e) => (
          <li
            key={`${e.repo}#${e.variant}`}
            className="flex flex-wrap items-center gap-3 py-2"
            data-testid="self-hosted-entry"
          >
            <div className="min-w-0 flex-1">
              <div className="truncate text-sm font-medium">{e.repo}</div>
              <div className="text-xs text-[var(--color-text-secondary)]">
                {t(`AI_MODELS.SELF_HOSTED.TASK_${e.task.toUpperCase().replace(/-/g, '_')}`)} ·{' '}
                <LicenseLabel license={e.license} info={e.licenseInfo} /> ·{' '}
                {formatBytes(e.sizeBytes)} · {runtimeLabel(t, e)}
              </div>
            </div>
            <HuggingFaceTrustBadge trust={e.trust} />
            {e.installation ? (
              <Badge variant={statusVariant(e.installation.status)}>
                {t('AI_MODELS.SELF_HOSTED.IS_INSTALLED')}
              </Badge>
            ) : (
              <Button
                size="sm"
                variant="primary"
                onPress={() =>
                  onInstall({
                    entry: e,
                    input: {
                      operation: 'install',
                      source: { type: 'huggingface', repo: e.repo, variant: e.variant },
                    },
                  })
                }
              >
                {t('AI_MODELS.SELF_HOSTED.INSTALL')}
              </Button>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}

export function SelfHostedModels() {
  const { t } = useI18n('workflows');
  const catalog = useHubCatalog();
  const [flow, setFlow] = useState<Flow | null>(null);
  const [importing, setImporting] = useState(false);
  const entries = catalog.data?.items ?? [];
  return (
    <Surface variant="card">
      <Surface.Body>
        <div className="space-y-6">
          <p className="text-sm text-[var(--color-text-secondary)]">
            {t('AI_MODELS.SELF_HOSTED.INTRO')}
          </p>
          <InstalledSection catalog={entries} onUpgrade={setFlow} />
          <PackageModels />
          {catalog.isLoading ? (
            <Spinner />
          ) : catalog.error ? (
            <p className="text-sm text-danger">{t('common:ERRORS.LOAD_FAILED')}</p>
          ) : (
            <CatalogSection
              items={entries}
              adminImportEnabled={catalog.data?.adminImportEnabled ?? false}
              onInstall={setFlow}
              onImport={() => setImporting(true)}
            />
          )}
        </div>
        {importing && (
          <ImportDialog
            onClose={() => setImporting(false)}
            onStart={(f) => {
              setImporting(false);
              setFlow(f);
            }}
          />
        )}
        {flow && <ConfirmDialog flow={flow} onClose={() => setFlow(null)} />}
      </Surface.Body>
    </Surface>
  );
}
