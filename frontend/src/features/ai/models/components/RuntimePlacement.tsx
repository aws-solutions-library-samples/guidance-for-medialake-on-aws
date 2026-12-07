/**
 * One self-hosted model's placement.
 *
 * - **Deployments**: a row per live Deployment with its location, role, driver, version and
 *   status. A passive member can be made active (manual failover, active-passive only) and a
 *   member removed (multi-member only; the last one goes by uninstalling).
 * - **Add location**: an enabled location that is not a member yet joins with the first
 *   member's profile, driver and image.
 * - **Rollout**: the open Rollout's waves and status, with abort while it runs and retry
 *   while its rollback failed.
 * - **Plans**: pending `followLocationSet` plans, confirmed or rejected here.
 * - **Policy**: the placement-policy editor (strategy, waves, abort thresholds, constraints)
 *   proposes a `placement-change`, previewed and confirmed like every other change.
 * - **Rollout members**: each member's outcome (status, error) and whether it may still bill.
 *
 * Every change is a placement preview and then one mutating call naming its previewId; that
 * call is the confirmation, so the dialog shows the preview before anything changes.
 */

import { useEffect, useState } from 'react';
import { Badge, Button, Dialog, Spinner } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { PlacementPolicyEditor } from './PlacementPolicyEditor';
import { toast } from '@/shared/toast';
import type { ApiError } from '@/shared/api';
import {
  useConfirmPlacement,
  usePlacementPreview,
  usePlanAction,
  useRolloutAction,
  useRuntimeLocations,
  type PlacementPreviewBody,
} from '../api';
import type {
  PlacementPreview,
  RuntimeDeploymentSummary,
  RuntimeInstallation,
  RuntimeRollout,
} from '../types';

const OPEN_ROLLOUT = new Set(['running', 'baking', 'aborting', 'rolling_back', 'rollback_failed']);
const MULTI = new Set(['active-active', 'active-passive']);

function errorMessage(err: unknown, fallback: string): string {
  const e = err as ApiError | undefined;
  return e?.message || fallback;
}

const statusVariant = (s: string): 'success' | 'warning' | 'danger' | 'default' =>
  s === 'ready' || s === 'completed'
    ? 'success'
    : s === 'failed' || s === 'rollback_failed' || s === 'cleanup_pending'
      ? 'danger'
      : s === 'removed'
        ? 'default'
        : 'warning';

/** The preview of one change and the confirming call. */
function PreviewDialog({
  body,
  title,
  onClose,
}: {
  body: PlacementPreviewBody;
  title: string;
  onClose: () => void;
}) {
  const { t } = useI18n(['workflows', 'common']);
  const preview = usePlacementPreview();
  const confirm = useConfirmPlacement();
  const [result, setResult] = useState<PlacementPreview | null>(null);
  const [ack, setAck] = useState(false);
  const { mutate: requestPreview } = preview;

  // One preview per dialog: the dialog is mounted for one change and closed after it.
  useEffect(() => {
    requestPreview(body, {
      onSuccess: (p) => setResult(p),
      onError: (err) => toast.error(errorMessage(err, t('common:ERRORS.GENERIC'))),
    });
  }, [body, requestPreview, t]);
  const softBreach = result?.warnings?.includes('BUDGET_SOFT_BREACH') ?? false;
  const applicable = result?.status === 'applicable';
  const run = () => {
    if (!result) return;
    confirm.mutate(
      { body, preview: result, acknowledgeBudgetBreach: softBreach && ack },
      {
        onSuccess: () => {
          toast.success(t('AI_MODELS.SELF_HOSTED.REQUEST_ACCEPTED'));
          onClose();
        },
        onError: (err) => toast.error(errorMessage(err, t('common:ERRORS.GENERIC'))),
      }
    );
  };

  return (
    <Dialog isOpen onClose={onClose} size="sm" aria-label={title}>
      <div className="space-y-3" data-testid="placement-preview-dialog">
        <h2 className="text-lg font-semibold">{title}</h2>
        {!result ? (
          <Spinner />
        ) : (
          <>
            <Badge variant={applicable ? 'success' : 'danger'}>{result.status}</Badge>
            {result.refusal && (
              <p className="text-sm text-danger" data-testid="placement-refusal">
                {result.refusal.code}: {result.refusal.message}
              </p>
            )}
            {(result.warnings ?? []).length > 0 && (
              <ul className="list-disc pl-5 text-sm" data-testid="placement-warnings">
                {result.warnings!.map((w) => (
                  <li key={w}>{t(`AI_MODELS.PLACEMENT.WARNING.${w}`, { defaultValue: w })}</li>
                ))}
              </ul>
            )}
            {result.estimates && (
              <dl className="grid grid-cols-2 gap-1 text-sm" data-testid="placement-estimates">
                {Object.entries(result.estimates).map(([k, v]) =>
                  typeof v === 'object' ? null : (
                    <div key={k} className="contents">
                      <dt className="text-[var(--color-text-secondary)]">{k}</dt>
                      <dd className="font-mono">{String(v)}</dd>
                    </div>
                  )
                )}
              </dl>
            )}
            {softBreach && (
              <label className="flex items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  checked={ack}
                  onChange={(e) => setAck(e.target.checked)}
                  data-testid="placement-budget-ack"
                />
                {t('AI_MODELS.PLACEMENT.ACK_BUDGET')}
              </label>
            )}
          </>
        )}
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onPress={onClose}>
            {t('common:ACTIONS.CANCEL')}
          </Button>
          <Button
            onPress={run}
            isDisabled={!applicable || (softBreach && !ack)}
            isPending={confirm.isPending}
            data-testid="placement-confirm"
          >
            {t('AI_MODELS.PLACEMENT.CONFIRM')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}

function RolloutBanner({ i, rollout }: { i: RuntimeInstallation; rollout: RuntimeRollout }) {
  const { t } = useI18n(['workflows', 'common']);
  const action = useRolloutAction();
  const act = (kind: 'abort' | 'retry') =>
    action.mutate(
      { installationId: i.installationId, rolloutId: rollout.rolloutId, action: kind },
      {
        onSuccess: () => toast.success(t('AI_MODELS.SELF_HOSTED.REQUEST_ACCEPTED')),
        onError: (err) => toast.error(errorMessage(err, t('common:ERRORS.GENERIC'))),
      }
    );
  const wave = rollout.waves[rollout.currentWave];
  return (
    <div
      className="flex flex-wrap items-center gap-2 rounded border border-[var(--color-border)] p-2 text-sm"
      data-testid="placement-rollout"
    >
      <span className="font-medium">
        {t('AI_MODELS.PLACEMENT.ROLLOUT', { operation: rollout.operation })}
      </span>
      <Badge variant={statusVariant(rollout.status)}>{rollout.status}</Badge>
      {wave && (
        <span className="text-[var(--color-text-secondary)]">
          {t('AI_MODELS.PLACEMENT.WAVE', {
            n: rollout.currentWave + 1,
            total: rollout.waves.length,
            name: wave.name,
            members: wave.members.join(', '),
          })}
        </span>
      )}
      {rollout.statusReason && (
        <span className="text-[var(--color-text-secondary)]">{rollout.statusReason}</span>
      )}
      <span className="flex-1" />
      {(rollout.status === 'running' || rollout.status === 'baking') && (
        <Button
          size="sm"
          variant="danger"
          onPress={() => act('abort')}
          isPending={action.isPending}
        >
          {t('AI_MODELS.PLACEMENT.ABORT')}
        </Button>
      )}
      {rollout.status === 'rollback_failed' && (
        <Button size="sm" onPress={() => act('retry')} isPending={action.isPending}>
          {t('AI_MODELS.PLACEMENT.RETRY_ROLLBACK')}
        </Button>
      )}
      {(rollout.members ?? []).length > 0 && (
        <ul className="w-full space-y-1 text-xs" data-testid="placement-rollout-members">
          {rollout.members!.map((m) => (
            <li
              key={m.deploymentId}
              className="flex flex-wrap items-center gap-2"
              data-testid="placement-rollout-member"
            >
              <span className="font-mono">{m.locationId}</span>
              <Badge variant={statusVariant(m.status)}>{m.status}</Badge>
              {m.errorCode && <span className="font-mono text-danger">{m.errorCode}</span>}
              {m.statusReason && (
                <span className="text-[var(--color-text-secondary)]">{m.statusReason}</span>
              )}
              <span className="text-[var(--color-text-secondary)]">
                {m.billing
                  ? t('AI_MODELS.PLACEMENT.MEMBER_BILLING', { resources: m.resources.join(', ') })
                  : t('AI_MODELS.PLACEMENT.MEMBER_NOT_BILLING')}
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function RuntimePlacement({ installation: i }: { installation: RuntimeInstallation }) {
  const { t } = useI18n(['workflows', 'common']);
  const locations = useRuntimeLocations();
  const plans = usePlanAction();
  const [change, setChange] = useState<{ body: PlacementPreviewBody; title: string } | null>(null);
  const [addTo, setAddTo] = useState('');
  const [editing, setEditing] = useState(false);

  const placement = i.placement;
  const live = i.deployments.filter((d) => d.status !== 'removed');
  const rollout = (i.rollouts ?? []).find((r) => OPEN_ROLLOUT.has(r.status));
  const multi = placement ? MULTI.has(placement.strategy) : false;
  const members = new Set((placement?.members ?? []).map((m) => m.locationId));
  const candidates = (locations.data ?? []).filter(
    (l) => l.status === 'enabled' && !members.has(l.locationId)
  );
  const template = placement?.members[0];
  const blocked = Boolean(rollout);

  const failover = (d: RuntimeDeploymentSummary) =>
    setChange({
      title: t('AI_MODELS.PLACEMENT.FAILOVER_TITLE', { location: d.locationId }),
      body: {
        operation: 'failover',
        installationId: i.installationId,
        promoteLocationId: d.locationId,
      },
    });
  const remove = (d: RuntimeDeploymentSummary) =>
    setChange({
      title: t('AI_MODELS.PLACEMENT.REMOVE_TITLE', { location: d.locationId }),
      body: {
        operation: 'remove-deployment',
        installationId: i.installationId,
        deploymentId: d.deploymentId,
      },
    });
  const add = () => {
    if (!template || !addTo) return;
    const passive = placement?.strategy === 'active-passive';
    const priority = Math.max(0, ...(placement?.members ?? []).map((m) => m.priority)) + 1;
    setChange({
      title: t('AI_MODELS.PLACEMENT.ADD_TITLE', { location: addTo }),
      body: {
        operation: 'add-deployment',
        installationId: i.installationId,
        member: {
          locationId: addTo,
          profile: template.profile,
          driver: template.driver,
          imageKey: template.imageKey,
          role: passive ? 'passive' : 'active',
          priority: passive ? priority : 0,
          weight: 1,
        },
      },
    });
  };
  const plan = (planId: string, action: 'confirm' | 'reject') =>
    plans.mutate(
      { installationId: i.installationId, planId, action },
      {
        onSuccess: () => toast.success(t('AI_MODELS.SELF_HOSTED.REQUEST_ACCEPTED')),
        onError: (err) => toast.error(errorMessage(err, t('common:ERRORS.GENERIC'))),
      }
    );

  return (
    <div className="space-y-2 pl-2" data-testid="runtime-placement">
      {placement && (
        <div className="flex items-center gap-2 text-xs text-[var(--color-text-secondary)]">
          <span>
            {t('AI_MODELS.PLACEMENT.SUMMARY', {
              strategy: placement.strategy,
              version: placement.policyVersion,
              minReady: placement.minReady,
            })}
          </span>
          <Button
            size="sm"
            variant="ghost"
            onPress={() => setEditing(true)}
            isDisabled={blocked}
            data-testid="placement-edit-policy"
          >
            {t('AI_MODELS.PLACEMENT.EDIT_POLICY')}
          </Button>
        </div>
      )}
      {rollout && <RolloutBanner i={i} rollout={rollout} />}
      {(i.pendingPlans ?? []).map((p) => (
        <div
          key={p.planId}
          className="flex flex-wrap items-center gap-2 rounded border border-[var(--color-border)] p-2 text-sm"
          data-testid="placement-plan"
        >
          <span className="font-medium">{t('AI_MODELS.PLACEMENT.PLAN')}</span>
          <span className="text-[var(--color-text-secondary)]">
            {t('AI_MODELS.PLACEMENT.PLAN_DIFF', {
              add: p.add.map((m) => m.locationId).join(', ') || '-',
              remove: p.remove.length,
              reason: p.reason ?? '',
            })}
          </span>
          <span className="flex-1" />
          <Button size="sm" onPress={() => plan(p.planId, 'confirm')} isDisabled={blocked}>
            {t('AI_MODELS.PLACEMENT.PLAN_CONFIRM')}
          </Button>
          <Button size="sm" variant="ghost" onPress={() => plan(p.planId, 'reject')}>
            {t('AI_MODELS.PLACEMENT.PLAN_REJECT')}
          </Button>
        </div>
      ))}
      <table className="w-full text-sm" data-testid="placement-deployments">
        <thead>
          <tr className="text-left text-xs text-[var(--color-text-secondary)]">
            <th>{t('AI_MODELS.PLACEMENT.COL_LOCATION')}</th>
            <th>{t('AI_MODELS.PLACEMENT.COL_ROLE')}</th>
            <th>{t('AI_MODELS.PLACEMENT.COL_DRIVER')}</th>
            <th>{t('AI_MODELS.PLACEMENT.COL_VERSION')}</th>
            <th>{t('AI_MODELS.PLACEMENT.COL_STATUS')}</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {live.map((d) => (
            <tr key={d.deploymentId} data-testid="placement-deployment">
              <td className="font-mono">{d.locationId}</td>
              <td>
                {d.role ?? 'active'}
                {placement?.strategy === 'active-passive' && d.role === 'passive'
                  ? ` (${d.priority ?? 0})`
                  : ''}
                {placement?.strategy === 'active-active' ? ` ×${d.weight ?? 1}` : ''}
              </td>
              <td className="font-mono text-xs">{d.driverId ?? ''}</td>
              <td className="font-mono text-xs">{d.currentVersion ?? '-'}</td>
              <td>
                <Badge variant={statusVariant(d.status)}>{d.status}</Badge>
                {d.statusReason && (
                  <span className="ml-1 text-xs text-[var(--color-text-secondary)]">
                    {d.statusReason}
                  </span>
                )}
              </td>
              <td className="space-x-1 text-right">
                {placement?.strategy === 'active-passive' &&
                  d.role === 'passive' &&
                  d.status === 'ready' && (
                    <Button
                      size="sm"
                      variant="secondary"
                      onPress={() => failover(d)}
                      isDisabled={blocked}
                    >
                      {t('AI_MODELS.PLACEMENT.MAKE_ACTIVE')}
                    </Button>
                  )}
                {multi && live.length > 1 && (
                  <Button size="sm" variant="ghost" onPress={() => remove(d)} isDisabled={blocked}>
                    {t('AI_MODELS.PLACEMENT.REMOVE')}
                  </Button>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {multi && (
        <div className="flex items-center gap-2">
          <select
            aria-label={t('AI_MODELS.PLACEMENT.ADD_LOCATION')}
            className="rounded border border-[var(--color-border)] bg-transparent p-1 text-sm"
            value={addTo}
            onChange={(e) => setAddTo(e.target.value)}
            data-testid="placement-add-select"
          >
            <option value="">{t('AI_MODELS.PLACEMENT.ADD_LOCATION')}</option>
            {candidates.map((l) => (
              <option key={l.locationId} value={l.locationId}>
                {l.locationId}
                {l.region ? ` · ${l.region}` : ''}
              </option>
            ))}
          </select>
          <Button size="sm" onPress={add} isDisabled={!addTo || blocked}>
            {t('AI_MODELS.PLACEMENT.ADD')}
          </Button>
        </div>
      )}
      {editing && placement && (
        <PlacementPolicyEditor
          placement={placement}
          onClose={() => setEditing(false)}
          onApply={(policy) => {
            setEditing(false);
            setChange({
              title: t('AI_MODELS.PLACEMENT.EDIT_TITLE'),
              body: {
                operation: 'placement-change',
                installationId: i.installationId,
                placement: policy,
              },
            });
          }}
        />
      )}
      {change && <PreviewDialog {...change} onClose={() => setChange(null)} />}
    </div>
  );
}
