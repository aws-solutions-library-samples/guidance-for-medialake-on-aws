/**
 * The Locations tab.
 *
 * Lists every runtime-model location with its account, region, status and last probe, and offers:
 * - **Attach**: a new location on a `PLATFORM` satellite. It starts `registering`; the location
 *   worker deploys its foundation and probes it. Attaching installs nothing.
 * - **Enable / Disable**: enabling a satellite location returns it to `probing`, and the worker
 *   enables it once its probe passes.
 * - **Probe now**, and **Decommission**, which asks first and is refused while any Deployment
 *   uses the location.
 *
 * `home` is listed but has no actions here: the deployment owns it.
 */

import { useState } from 'react';
import { Link } from '@tanstack/react-router';
import { Badge, Button, Dialog, Input, Spinner } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { toast } from '@/shared/toast';
import type { ApiError } from '@/shared/api';
import {
  useAttachLocation,
  useDecommissionLocation,
  usePlatformSatellites,
  useProbeLocation,
  useRuntimeLocations,
  useSetLocationEnabled,
} from '../api';
import type { RuntimeLocation } from '../types';

const LOCATION_ID = /^loc-[a-z0-9][a-z0-9-]{1,60}$/;

function errorMessage(err: unknown, fallback: string): string {
  const e = err as ApiError & { code?: string };
  return e?.message || e?.code || fallback;
}

const statusVariant = (s: string): 'success' | 'warning' | 'danger' | 'default' =>
  s === 'enabled'
    ? 'success'
    : s === 'degraded' || s === 'cleanup_pending' || s === 'cleanup_abandoned'
      ? 'danger'
      : s === 'disabled' || s === 'decommissioned'
        ? 'default'
        : 'warning';

function AttachDialog({ onClose }: { onClose: () => void }) {
  const { t } = useI18n('workflows');
  const satellites = usePlatformSatellites(true);
  const attach = useAttachLocation();
  const [locationId, setLocationId] = useState('');
  const [satelliteId, setSatelliteId] = useState('');
  const valid = LOCATION_ID.test(locationId) && Boolean(satelliteId);
  const active = (satellites.data ?? []).filter((s) => s.status === 'active');
  // Suggest `loc-<region>` for the chosen satellite until the admin types their own id.
  const [edited, setEdited] = useState(false);
  const choose = (id: string) => {
    setSatelliteId(id);
    const sat = active.find((s) => s.satelliteId === id);
    if (sat && !edited) setLocationId(`loc-${sat.region}`);
  };
  const submit = () =>
    attach.mutate(
      { locationId, satelliteId, networkProfile: 'managed' },
      {
        onSuccess: () => {
          toast.success(t('AI_MODELS.LOCATIONS.ATTACH_STARTED', { id: locationId }));
          onClose();
        },
        onError: (err) => toast.error(errorMessage(err, t('common:ERRORS.GENERIC'))),
      }
    );
  return (
    <Dialog isOpen onClose={onClose} size="sm" aria-label={t('AI_MODELS.LOCATIONS.ATTACH_TITLE')}>
      <div className="space-y-4" data-testid="locations-attach">
        <h2 className="text-lg font-semibold">{t('AI_MODELS.LOCATIONS.ATTACH_TITLE')}</h2>
        <p className="text-sm text-[var(--color-text-secondary)]">
          {t('AI_MODELS.LOCATIONS.ATTACH_DESC')}
        </p>
        {!satellites.isLoading && active.length === 0 && (
          <div
            className="rounded border border-[var(--color-border)] p-3 text-sm"
            data-testid="locations-no-satellites"
          >
            <p>{t('AI_MODELS.LOCATIONS.NO_PLATFORM_SATELLITES')}</p>
            <Link
              to="/platform/regions"
              search={{ owner: 'platform' }}
              className="mt-1 inline-block text-[var(--color-primary)] underline"
              onClick={onClose}
            >
              {t('AI_MODELS.LOCATIONS.ENABLE_PLATFORM_REGION')}
            </Link>
          </div>
        )}
        <Input
          label={t('AI_MODELS.LOCATIONS.LOCATION_ID')}
          value={locationId}
          onChange={(v) => {
            setEdited(true);
            setLocationId(v);
          }}
          placeholder={t('AI_MODELS.LOCATIONS.LOCATION_ID_HINT')}
        />
        <label className="block text-sm">
          <span className="mb-1 block font-medium">{t('AI_MODELS.LOCATIONS.SATELLITE')}</span>
          {satellites.isLoading ? (
            <Spinner />
          ) : (
            <select
              aria-label={t('AI_MODELS.LOCATIONS.SATELLITE')}
              className="w-full rounded border border-[var(--color-border)] bg-transparent p-2"
              value={satelliteId}
              onChange={(e) => choose(e.target.value)}
            >
              <option value="">{t('AI_MODELS.LOCATIONS.CHOOSE_SATELLITE')}</option>
              {active.map((s) => (
                <option key={s.satelliteId} value={s.satelliteId}>
                  {s.accountId} · {s.region}
                  {s.displayName ? ` · ${s.displayName}` : ''}
                </option>
              ))}
            </select>
          )}
        </label>
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onPress={onClose}>
            {t('common:ACTIONS.CANCEL')}
          </Button>
          <Button isDisabled={!valid} onPress={submit} isPending={attach.isPending}>
            {t('AI_MODELS.LOCATIONS.ATTACH')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}

export function RuntimeLocations() {
  const { t } = useI18n('workflows');
  const { data, isLoading, error } = useRuntimeLocations();
  const setEnabled = useSetLocationEnabled();
  const probe = useProbeLocation();
  const decommission = useDecommissionLocation();
  const [attaching, setAttaching] = useState(false);
  const [confirm, setConfirm] = useState<RuntimeLocation | null>(null);

  if (isLoading) return <Spinner />;
  if (error) return <p className="text-sm text-danger">{t('common:ERRORS.LOAD_FAILED')}</p>;
  const items = (data ?? []).filter((l) => l.status !== 'decommissioned');
  const opts = (done?: () => void) => ({
    onSuccess: () => {
      toast.success(t('AI_MODELS.LOCATIONS.REQUEST_ACCEPTED'));
      done?.();
    },
    onError: (err: unknown) => toast.error(errorMessage(err, t('common:ERRORS.GENERIC'))),
  });

  return (
    <section className="space-y-3" data-testid="runtime-locations">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm text-[var(--color-text-secondary)]">
          {t('AI_MODELS.LOCATIONS.INTRO')}
        </p>
        <Button size="sm" onPress={() => setAttaching(true)}>
          {t('AI_MODELS.LOCATIONS.ATTACH')}
        </Button>
      </div>
      <ul className="divide-y divide-[var(--color-border)]">
        {items.map((l) => {
          const satellite = l.kind === 'satellite';
          const canDisable = ['enabled', 'degraded', 'probing'].includes(l.status);
          const canProbe =
            satellite && ['enabled', 'degraded', 'probing', 'disabled'].includes(l.status);
          const canDecommission =
            satellite &&
            !['decommissioning', 'cleanup_pending', 'cleanup_abandoned'].includes(l.status);
          return (
            <li
              key={l.locationId}
              className="flex flex-wrap items-center gap-3 py-2"
              data-testid="location-row"
            >
              <div className="min-w-0 flex-1">
                <div className="truncate text-sm font-medium">{l.locationId}</div>
                <div className="font-mono text-xs text-[var(--color-text-secondary)]">
                  {l.accountId} · {l.region}
                  {l.kind === 'home' ? ` · ${t('AI_MODELS.LOCATIONS.HOME')}` : ''}
                </div>
              </div>
              <Badge variant={statusVariant(l.status)}>
                {t(`AI_MODELS.LOCATIONS.STATUS.${l.status.toUpperCase()}`)}
              </Badge>
              {satellite && canDisable && (
                <Button
                  size="sm"
                  variant="secondary"
                  onPress={() => setEnabled.mutate({ location: l, enabled: false }, opts())}
                >
                  {t('AI_MODELS.LOCATIONS.DISABLE')}
                </Button>
              )}
              {satellite && l.status === 'disabled' && (
                <Button
                  size="sm"
                  variant="secondary"
                  onPress={() => setEnabled.mutate({ location: l, enabled: true }, opts())}
                >
                  {t('AI_MODELS.LOCATIONS.ENABLE')}
                </Button>
              )}
              {canProbe && (
                <Button
                  size="sm"
                  variant="ghost"
                  onPress={() => probe.mutate(l.locationId, opts())}
                >
                  {t('AI_MODELS.LOCATIONS.PROBE')}
                </Button>
              )}
              {canDecommission && (
                <Button size="sm" variant="danger" onPress={() => setConfirm(l)}>
                  {t('AI_MODELS.LOCATIONS.DECOMMISSION')}
                </Button>
              )}
            </li>
          );
        })}
      </ul>
      {attaching && <AttachDialog onClose={() => setAttaching(false)} />}
      <Dialog
        isOpen={confirm !== null}
        onClose={() => setConfirm(null)}
        size="sm"
        aria-label={t('AI_MODELS.LOCATIONS.DECOMMISSION_TITLE', { id: confirm?.locationId ?? '' })}
      >
        {confirm && (
          <div className="space-y-4" data-testid="locations-confirm-decommission">
            <h2 className="text-lg font-semibold">
              {t('AI_MODELS.LOCATIONS.DECOMMISSION_TITLE', { id: confirm.locationId })}
            </h2>
            <p className="text-sm text-[var(--color-text-secondary)]">
              {t('AI_MODELS.LOCATIONS.DECOMMISSION_DESC')}
            </p>
            <div className="flex justify-end gap-2">
              <Button variant="ghost" onPress={() => setConfirm(null)}>
                {t('common:ACTIONS.CANCEL')}
              </Button>
              <Button
                variant="danger"
                isPending={decommission.isPending}
                onPress={() =>
                  decommission.mutate(
                    confirm.locationId,
                    opts(() => setConfirm(null))
                  )
                }
              >
                {t('AI_MODELS.LOCATIONS.DECOMMISSION')}
              </Button>
            </div>
          </div>
        )}
      </Dialog>
    </section>
  );
}
