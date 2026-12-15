/**
 * The built-in models section of the Self-hosted tab: the models Media Lake ships itself
 * (Demucs, All-In-One, DINOv2, Whisper, MOSS and the rest), each with an Install action.
 *
 * Installing is the same two steps as any other model. The dialog first asks the server for a
 * placement preview (what would run, its rate, or why it cannot), and only its Install button,
 * which shows the instance or Lambda size and the cost basis, starts the install.
 */

import { useEffect, useRef, useState } from 'react';
import { Badge, Button, Dialog, Spinner } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { toast } from '@/shared/toast';
import type { ApiError } from '@/shared/api';
import { useCreatePackagePreview, useInstallPackage, usePackageCatalog } from '../api';
import { LicenseLabel } from './LicenseLabel';
import type { PackageCatalogEntry, PlacementPreview } from '../types';

function errorMessage(err: unknown, fallback: string): string {
  const e = err as ApiError & { code?: string };
  return e?.message || e?.code || fallback;
}

const installedVariant = (s: string): 'success' | 'warning' | 'danger' | 'default' =>
  s === 'ready' ? 'success' : s === 'failed' || s === 'unavailable' ? 'danger' : 'warning';

function runsOn(t: (k: string, o?: Record<string, unknown>) => string, e: PackageCatalogEntry) {
  if (e.serving?.kind === 'lambda') {
    return t('AI_MODELS.SELF_HOSTED.RUNS_ON_LAMBDA_SHORT');
  }
  return e.instanceType ?? '—';
}

function InstallDialog({ entry, onClose }: { entry: PackageCatalogEntry; onClose: () => void }) {
  const { t } = useI18n('workflows');
  const createPreview = useCreatePackagePreview();
  const install = useInstallPackage();
  const [preview, setPreview] = useState<PlacementPreview | null>(null);
  const asked = useRef(false);
  const { mutate } = createPreview;
  useEffect(() => {
    if (asked.current) return;
    asked.current = true;
    mutate(entry, { onSuccess: setPreview });
  }, [mutate, entry]);

  const isLambda = entry.serving?.kind === 'lambda';
  const estimates = preview?.members?.[0]?.estimates ?? preview?.estimates;
  const refusal =
    preview && preview.status !== 'applicable'
      ? (preview.refusal ?? {
          code: preview.members?.[0]?.refusalCode ?? 'REFUSED',
          message: preview.members?.[0]?.message ?? '',
        })
      : null;

  const confirm = () => {
    if (!preview) return;
    install.mutate(
      { preview, entry },
      {
        onSuccess: () => {
          toast.success(t('AI_MODELS.SELF_HOSTED.INSTALL_STARTED'));
          onClose();
        },
        onError: (err: unknown) => toast.error(errorMessage(err, t('common:ERRORS.GENERIC'))),
      }
    );
  };

  return (
    <Dialog
      isOpen
      onClose={onClose}
      size="md"
      aria-label={t('AI_MODELS.SELF_HOSTED.INSTALL_TITLE', { repo: entry.name })}
    >
      <div className="space-y-4" data-testid="package-confirm">
        <h2 className="text-lg font-semibold text-[var(--color-text)]">
          {t('AI_MODELS.SELF_HOSTED.INSTALL_TITLE', { repo: entry.name })}
        </h2>
        <p className="text-sm text-[var(--color-text-secondary)]">{entry.description}</p>
        <dl className="grid grid-cols-[auto,1fr] gap-x-4 gap-y-1 text-sm">
          <dt className="text-[var(--color-text-secondary)]">
            {t('AI_MODELS.SELF_HOSTED.PACKAGE_VERSION')}
          </dt>
          <dd className="font-mono text-xs">{entry.version}</dd>
          <dt className="text-[var(--color-text-secondary)]">
            {t('AI_MODELS.SELF_HOSTED.LICENSE')}
          </dt>
          <dd>
            <LicenseLabel license={entry.license} info={entry.licenseInfo} />
          </dd>
          {isLambda ? (
            <>
              <dt className="text-[var(--color-text-secondary)]">
                {t('AI_MODELS.SELF_HOSTED.RUNS_ON')}
              </dt>
              <dd data-testid="package-instance">
                {t('AI_MODELS.SELF_HOSTED.RUNS_ON_LAMBDA', {
                  memory: entry.serving?.memoryMb ?? '—',
                  timeout: entry.serving?.timeoutSeconds ?? '—',
                })}
              </dd>
              <dt className="text-[var(--color-text-secondary)]">
                {t('AI_MODELS.SELF_HOSTED.COST_BASIS')}
              </dt>
              <dd>{t('AI_MODELS.SELF_HOSTED.COST_BASIS_INVOCATION')}</dd>
            </>
          ) : (
            <>
              <dt className="text-[var(--color-text-secondary)]">
                {t('AI_MODELS.SELF_HOSTED.INSTANCE')}
              </dt>
              <dd data-testid="package-instance">
                {estimates?.instanceType ?? entry.instanceType ?? '—'}
              </dd>
              <dt className="text-[var(--color-text-secondary)]">
                {t('AI_MODELS.SELF_HOSTED.HOURLY_RATE')}
              </dt>
              <dd data-testid="package-rate">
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
        </dl>
        {refusal && (
          <p className="text-sm text-danger" role="alert" data-testid="package-preview-refused">
            <Badge variant="danger">{refusal.code}</Badge> {refusal.message}
          </p>
        )}
        {createPreview.isError && (
          <p className="text-sm text-danger" role="alert">
            {errorMessage(createPreview.error, t('common:ERRORS.GENERIC'))}
          </p>
        )}
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onPress={onClose}>
            {t('common:ACTIONS.CANCEL')}
          </Button>
          <Button
            variant="primary"
            isDisabled={preview?.status !== 'applicable'}
            isPending={install.isPending}
            onPress={confirm}
          >
            {t('AI_MODELS.SELF_HOSTED.INSTALL')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}

export function PackageModels() {
  const { t } = useI18n('workflows');
  const { data, isLoading, error } = usePackageCatalog();
  const [installing, setInstalling] = useState<PackageCatalogEntry | null>(null);
  const items = data ?? [];
  return (
    <section className="space-y-2" data-testid="package-catalog">
      <h3 className="text-sm font-semibold">{t('AI_MODELS.SELF_HOSTED.PACKAGES')}</h3>
      <p className="text-xs text-[var(--color-text-secondary)]">
        {t('AI_MODELS.SELF_HOSTED.PACKAGES_DESC')}
      </p>
      {isLoading && <Spinner />}
      {error && <p className="text-sm text-danger">{t('common:ERRORS.LOAD_FAILED')}</p>}
      <ul className="divide-y divide-[var(--color-border)]">
        {items.map((e) => (
          <li
            key={e.modelId}
            className="flex flex-wrap items-center gap-3 py-2"
            data-testid="package-entry"
          >
            <div className="min-w-0 flex-1">
              <div className="truncate text-sm font-medium">{e.name}</div>
              <div className="text-xs text-[var(--color-text-secondary)]">
                {t(`AI_MODELS.SELF_HOSTED.CAPABILITY_${e.capability.toUpperCase()}`, {
                  defaultValue: e.capability,
                })}{' '}
                · <LicenseLabel license={e.license} info={e.licenseInfo} /> · {runsOn(t, e)}
              </div>
              <div className="truncate text-xs text-[var(--color-text-secondary)]">
                {e.description}
              </div>
            </div>
            {e.installation ? (
              <Badge variant={installedVariant(e.installation.status)}>
                {t('AI_MODELS.SELF_HOSTED.IS_INSTALLED')}
              </Badge>
            ) : (
              <Button size="sm" variant="primary" onPress={() => setInstalling(e)}>
                {t('AI_MODELS.SELF_HOSTED.INSTALL')}
              </Button>
            )}
          </li>
        ))}
      </ul>
      {installing && <InstallDialog entry={installing} onClose={() => setInstalling(null)} />}
    </section>
  );
}
