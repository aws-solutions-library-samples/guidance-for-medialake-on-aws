/**
 * Edit one model's placement policy.
 *
 * The form starts from the policy the installation has: strategy, minReady, partial-failure
 * handling, followLocationSet, failover, the rollout waves and abort thresholds, and the
 * the placement constraints. Members are kept; adding or removing one is its own change. Switching
 * strategy re-derives roles (active-active: all active; active-passive: the first member
 * active and the rest passive by order; single: the first member only).
 *
 * Applying does not change anything: it hands the proposed policy to the caller, which opens
 * the `placement-change` preview. The one call naming that preview is the confirmation.
 */

import { useState, type ReactNode } from 'react';
import { Button, Dialog } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import type { RuntimePlacementPolicyBody, RuntimePlacementSummary } from '../types';
import { buildPolicy, toWaveRows, type WaveRow } from './placementPolicy';

const STRATEGIES = ['single', 'active-active', 'active-passive'] as const;
const PARTIAL = ['keep-successful', 'rollback-all'] as const;
const FAILOVER = ['none', 'before-acceptance'] as const;

const inputClass =
  'w-full rounded border border-[var(--color-border)] bg-transparent p-1 text-sm font-mono';

function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <label className="flex flex-col gap-1 text-xs text-[var(--color-text-secondary)]">
      {label}
      {children}
    </label>
  );
}

export function PlacementPolicyEditor({
  placement,
  onApply,
  onClose,
}: {
  placement: RuntimePlacementSummary;
  onApply: (policy: RuntimePlacementPolicyBody) => void;
  onClose: () => void;
}) {
  const { t } = useI18n(['workflows', 'common']);
  const c = placement.constraints ?? {};
  const a = placement.abort ?? {};
  const [strategy, setStrategy] = useState(placement.strategy);
  const [minReady, setMinReady] = useState(String(placement.minReady));
  const [onPartialFailure, setOnPartialFailure] = useState(
    placement.onPartialFailure ?? 'keep-successful'
  );
  const [followLocationSet, setFollow] = useState(Boolean(placement.followLocationSet));
  const [failoverMode, setFailoverMode] = useState(placement.failoverMode ?? 'none');
  const [unhealthyFor, setUnhealthyFor] = useState(placement.failoverUnhealthyFor ?? '');
  const [planDeadline, setPlanDeadline] = useState(placement.planDeadline || 'PT8H');
  const [waves, setWaves] = useState<WaveRow[]>(toWaveRows(placement.waves));
  const [maxFailed, setMaxFailed] = useState(a.maxFailedDeployments?.toString() ?? '');
  const [maxErrorRate, setMaxErrorRate] = useState(a.maxErrorRatePct?.toString() ?? '');
  const [abortWindow, setAbortWindow] = useState(a.window ?? '');
  const [jurisdictions, setJurisdictions] = useState((c.allowedJurisdictions ?? []).join(', '));
  const [residencyTags, setResidencyTags] = useState((c.allowedResidencyTags ?? []).join(', '));
  const [transferGb, setTransferGb] = useState(c.maxCrossRegionTransferGBPerDay?.toString() ?? '');
  const [latencyMs, setLatencyMs] = useState(c.maxAddedLatencyMs?.toString() ?? '');
  const [monthlyUsd, setMonthlyUsd] = useState(c.maxMonthlyCostUsd?.toString() ?? '');

  const minReadyN = Number(minReady);
  const wavesValid = waves.every((w) => w.name.trim() && w.deadline.trim() && w.members.trim());
  const valid = Number.isInteger(minReadyN) && minReadyN >= 0 && waves.length > 0 && wavesValid;
  const setWave = (n: number, update: Partial<WaveRow>) =>
    setWaves((ws) => ws.map((w, i) => (i === n ? { ...w, ...update } : w)));

  const apply = () =>
    onApply(
      buildPolicy({
        strategy,
        members: placement.members,
        minReady: minReadyN,
        onPartialFailure,
        followLocationSet,
        failoverMode,
        unhealthyFor,
        planDeadline,
        waves,
        maxFailed,
        maxErrorRate,
        window: abortWindow,
        jurisdictions,
        residencyTags,
        transferGb,
        latencyMs,
        monthlyUsd,
      })
    );

  return (
    <Dialog isOpen onClose={onClose} size="lg" aria-label={t('AI_MODELS.PLACEMENT.EDIT_TITLE')}>
      <div className="space-y-4" data-testid="placement-policy-editor">
        <h2 className="text-lg font-semibold">{t('AI_MODELS.PLACEMENT.EDIT_TITLE')}</h2>
        <div className="grid grid-cols-2 gap-3">
          <Field label={t('AI_MODELS.PLACEMENT.FIELD_STRATEGY')}>
            <select
              className={inputClass}
              value={strategy}
              onChange={(e) => setStrategy(e.target.value)}
              data-testid="policy-strategy"
            >
              {STRATEGIES.map((s) => (
                <option key={s} value={s}>
                  {t(`AI_MODELS.PLACEMENT.STRATEGY.${s.toUpperCase().replace('-', '_')}`, {
                    defaultValue: s,
                  })}
                </option>
              ))}
            </select>
          </Field>
          <Field label={t('AI_MODELS.PLACEMENT.FIELD_MIN_READY')}>
            <input
              className={inputClass}
              type="number"
              min={0}
              value={minReady}
              onChange={(e) => setMinReady(e.target.value)}
              data-testid="policy-min-ready"
            />
          </Field>
          <Field label={t('AI_MODELS.PLACEMENT.FIELD_PARTIAL')}>
            <select
              className={inputClass}
              value={onPartialFailure}
              onChange={(e) => setOnPartialFailure(e.target.value)}
              data-testid="policy-partial"
            >
              {PARTIAL.map((s) => (
                <option key={s} value={s}>
                  {s}
                </option>
              ))}
            </select>
          </Field>
          <Field label={t('AI_MODELS.PLACEMENT.FIELD_PLAN_DEADLINE')}>
            <input
              className={inputClass}
              value={planDeadline}
              onChange={(e) => setPlanDeadline(e.target.value)}
              data-testid="policy-plan-deadline"
            />
          </Field>
          <Field label={t('AI_MODELS.PLACEMENT.FIELD_FAILOVER')}>
            <select
              className={inputClass}
              value={failoverMode}
              onChange={(e) => setFailoverMode(e.target.value)}
              data-testid="policy-failover"
            >
              {FAILOVER.map((s) => (
                <option key={s} value={s}>
                  {s}
                </option>
              ))}
            </select>
          </Field>
          <Field label={t('AI_MODELS.PLACEMENT.FIELD_UNHEALTHY_FOR')}>
            <input
              className={inputClass}
              value={unhealthyFor}
              placeholder="PT5M"
              onChange={(e) => setUnhealthyFor(e.target.value)}
              data-testid="policy-unhealthy-for"
            />
          </Field>
        </div>
        <label className="flex items-center gap-2 text-sm">
          <input
            type="checkbox"
            checked={followLocationSet}
            onChange={(e) => setFollow(e.target.checked)}
            data-testid="policy-follow"
          />
          {t('AI_MODELS.PLACEMENT.FIELD_FOLLOW')}
        </label>

        <fieldset className="space-y-2">
          <legend className="text-sm font-medium">{t('AI_MODELS.PLACEMENT.WAVES')}</legend>
          <p className="text-xs text-[var(--color-text-secondary)]">
            {t('AI_MODELS.PLACEMENT.WAVES_HINT')}
          </p>
          {waves.map((w, n) => (
            <div
              key={n}
              className="grid grid-cols-[1fr_2fr_1fr_1fr_auto] gap-2"
              data-testid="policy-wave"
            >
              <input
                className={inputClass}
                aria-label={t('AI_MODELS.PLACEMENT.WAVE_NAME')}
                value={w.name}
                onChange={(e) => setWave(n, { name: e.target.value })}
              />
              <input
                className={inputClass}
                aria-label={t('AI_MODELS.PLACEMENT.WAVE_MEMBERS')}
                value={w.members}
                onChange={(e) => setWave(n, { members: e.target.value })}
              />
              <input
                className={inputClass}
                aria-label={t('AI_MODELS.PLACEMENT.WAVE_DEADLINE')}
                value={w.deadline}
                onChange={(e) => setWave(n, { deadline: e.target.value })}
              />
              <input
                className={inputClass}
                aria-label={t('AI_MODELS.PLACEMENT.WAVE_BAKE')}
                placeholder="PT30M"
                value={w.bake}
                onChange={(e) => setWave(n, { bake: e.target.value })}
              />
              <Button
                size="sm"
                variant="ghost"
                onPress={() => setWaves((ws) => ws.filter((_, i) => i !== n))}
                isDisabled={waves.length === 1}
              >
                {t('AI_MODELS.PLACEMENT.REMOVE')}
              </Button>
            </div>
          ))}
          <Button
            size="sm"
            variant="secondary"
            onPress={() =>
              setWaves((ws) => [
                ...ws,
                { name: `wave-${ws.length + 1}`, members: '*', deadline: 'PT8H', bake: '' },
              ])
            }
            data-testid="policy-add-wave"
          >
            {t('AI_MODELS.PLACEMENT.ADD_WAVE')}
          </Button>
        </fieldset>

        <fieldset className="grid grid-cols-3 gap-3">
          <legend className="col-span-3 text-sm font-medium">
            {t('AI_MODELS.PLACEMENT.ABORT_THRESHOLDS')}
          </legend>
          <Field label={t('AI_MODELS.PLACEMENT.FIELD_MAX_FAILED')}>
            <input
              className={inputClass}
              type="number"
              min={0}
              value={maxFailed}
              onChange={(e) => setMaxFailed(e.target.value)}
            />
          </Field>
          <Field label={t('AI_MODELS.PLACEMENT.FIELD_MAX_ERROR_RATE')}>
            <input
              className={inputClass}
              type="number"
              min={0}
              max={100}
              value={maxErrorRate}
              onChange={(e) => setMaxErrorRate(e.target.value)}
            />
          </Field>
          <Field label={t('AI_MODELS.PLACEMENT.FIELD_WINDOW')}>
            <input
              className={inputClass}
              value={abortWindow}
              onChange={(e) => setAbortWindow(e.target.value)}
            />
          </Field>
        </fieldset>

        <fieldset className="grid grid-cols-2 gap-3">
          <legend className="col-span-2 text-sm font-medium">
            {t('AI_MODELS.PLACEMENT.CONSTRAINTS')}
          </legend>
          <Field label={t('AI_MODELS.PLACEMENT.FIELD_JURISDICTIONS')}>
            <input
              className={inputClass}
              value={jurisdictions}
              placeholder="EU, UK"
              onChange={(e) => setJurisdictions(e.target.value)}
              data-testid="policy-jurisdictions"
            />
          </Field>
          <Field label={t('AI_MODELS.PLACEMENT.FIELD_RESIDENCY_TAGS')}>
            <input
              className={inputClass}
              value={residencyTags}
              onChange={(e) => setResidencyTags(e.target.value)}
            />
          </Field>
          <Field label={t('AI_MODELS.PLACEMENT.FIELD_TRANSFER_GB')}>
            <input
              className={inputClass}
              type="number"
              min={0}
              value={transferGb}
              onChange={(e) => setTransferGb(e.target.value)}
            />
          </Field>
          <Field label={t('AI_MODELS.PLACEMENT.FIELD_LATENCY_MS')}>
            <input
              className={inputClass}
              type="number"
              min={0}
              value={latencyMs}
              onChange={(e) => setLatencyMs(e.target.value)}
            />
          </Field>
          <Field label={t('AI_MODELS.PLACEMENT.FIELD_MONTHLY_USD')}>
            <input
              className={inputClass}
              type="number"
              min={0}
              value={monthlyUsd}
              onChange={(e) => setMonthlyUsd(e.target.value)}
              data-testid="policy-monthly-usd"
            />
          </Field>
        </fieldset>
        <p className="text-xs text-[var(--color-text-secondary)]">
          {t('AI_MODELS.PLACEMENT.EDIT_HINT')}
        </p>
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onPress={onClose}>
            {t('common:ACTIONS.CANCEL')}
          </Button>
          <Button onPress={apply} isDisabled={!valid} data-testid="policy-preview">
            {t('AI_MODELS.PLACEMENT.PREVIEW_CHANGE')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}
