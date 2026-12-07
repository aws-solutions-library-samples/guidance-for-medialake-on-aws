/**
 * The Hugging Face provider card.
 *
 * Shows what decides where a tenant's data goes and who pays:
 * - billing in effect (personal account or organization);
 * - each downstream company with its data posture, whether it is allowed, and whether
 *   an admin accepted a posture that is not "does not train";
 * - the shipped recommendation, naming the companies it would send data to, applied
 *   with "Use recommended";
 * - the model allowlist beyond the reviewed models.
 *
 * Every change goes through the provider update, so the server's checks apply: an
 * unaccepted posture is refused, billing changes re-check the token, and a stale
 * recommendation version answers RECOMMENDATION_CHANGED.
 */

import { useState } from 'react';
import {
  Badge,
  Button,
  Dialog,
  Input,
  Radio,
  RadioGroup,
  Spinner,
  Surface,
  Switch,
} from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { toast } from '@/shared/toast';
import type { ApiError } from '@/shared/api';
import { useHuggingFaceSettings, useUpdateHuggingFaceSettings } from '../api';
import type {
  HuggingFaceDownstreamView,
  HuggingFaceTrust,
  HuggingFaceSettingsPatch,
  TrainsOnInputPosture,
} from '../types';

/** Repo ids as the Hub writes them: `owner/name`. */
const REPO_ID = /^[A-Za-z0-9][\w.-]*\/[\w.-]+$/;

const postureVariant: Record<TrainsOnInputPosture, 'success' | 'warning' | 'danger'> = {
  false: 'success',
  unknown: 'warning',
  true: 'danger',
};

function errorCode(err: unknown): string | undefined {
  return (err as ApiError | undefined)?.code;
}

export function PostureBadge({ posture }: { posture: TrainsOnInputPosture }) {
  const { t } = useI18n('workflows');
  return (
    <Badge variant={postureVariant[posture]}>
      {t(`AI_MODELS.HUGGINGFACE.POSTURE_${posture.toUpperCase()}`)}
    </Badge>
  );
}

export function HuggingFaceProviderCard({ providerId }: { providerId: string }) {
  const { t } = useI18n('workflows');
  const { data, isLoading, error } = useHuggingFaceSettings(providerId);
  const update = useUpdateHuggingFaceSettings(providerId);
  const [billTo, setBillTo] = useState<string | null>(null);
  const [newModel, setNewModel] = useState('');
  const [confirming, setConfirming] = useState<HuggingFaceDownstreamView | null>(null);

  const save = (patch: HuggingFaceSettingsPatch, done?: string) =>
    update.mutate(patch, {
      onSuccess: () => toast.success(done ?? t('AI_MODELS.HUGGINGFACE.SAVED')),
      onError: (err) => {
        const code = errorCode(err);
        if (code === 'RECOMMENDATION_CHANGED') {
          toast.error(t('AI_MODELS.HUGGINGFACE.RECOMMENDATION_CHANGED'));
        } else if (code === 'PROVIDER_UNAVAILABLE' || code === 'SERVICE_UNAVAILABLE') {
          toast.error(t('AI_MODELS.HUGGINGFACE.HUB_UNAVAILABLE'));
        } else {
          toast.error((err as Error)?.message || t('common:ERRORS.GENERIC'));
        }
      },
    });

  if (isLoading) {
    return (
      <Surface variant="card">
        <Surface.Body>
          <div className="flex justify-center py-6">
            <Spinner />
          </div>
        </Surface.Body>
      </Surface>
    );
  }
  if (error || !data) {
    return (
      <Surface variant="card">
        <Surface.Body>
          <p className="text-sm text-danger">{t('common:ERRORS.LOAD_FAILED')}</p>
        </Surface.Body>
      </Surface>
    );
  }

  const busy = update.isPending;
  const toggleDownstream = (d: HuggingFaceDownstreamView, on: boolean) => {
    if (on && d.needsAcceptance && !d.acceptance) {
      // A posture other than "does not train" is an explicit decision: ask first,
      // naming the company and what it may do with the data.
      setConfirming(d);
      return;
    }
    const next = on
      ? [...new Set([...data.allowedDownstream, d.id])]
      : data.allowedDownstream.filter((x) => x !== d.id);
    save({ allowedDownstream: next });
  };
  const confirmAcceptance = () => {
    if (!confirming) return;
    save({
      allowedDownstream: [...new Set([...data.allowedDownstream, confirming.id])],
      acceptPosture: [confirming.id],
    });
    setConfirming(null);
  };
  const reviewed = new Set(data.remoteModels.map((m) => m.repo));
  const rec = data.recommendation;
  const pendingBillTo = billTo ?? data.billTo ?? '';

  return (
    <Surface variant="card" data-testid="huggingface-provider-card">
      <Surface.Body>
        <div className="space-y-6">
          <h2 className="text-sm font-semibold text-[var(--color-text)]">
            {t('AI_MODELS.HUGGINGFACE.TITLE')}
          </h2>

          {/* Billing */}
          <section aria-labelledby="hf-billing" className="space-y-2">
            <h3
              id="hf-billing"
              className="text-xs font-semibold uppercase text-[var(--color-text-secondary)]"
            >
              {t('AI_MODELS.HUGGINGFACE.BILLING')}
            </h3>
            <RadioGroup
              label={t('AI_MODELS.HUGGINGFACE.BILLING_MODE')}
              value={data.billingMode}
              orientation="horizontal"
              isDisabled={busy}
              onChange={(v) => {
                if (v === 'personal') save({ billingMode: 'personal', billTo: null });
                // Organization needs the org name before it can be saved.
                if (v === 'organization' && pendingBillTo)
                  save({ billingMode: 'organization', billTo: pendingBillTo });
                if (v === 'organization' && !pendingBillTo) setBillTo('');
              }}
            >
              <Radio value="personal">{t('AI_MODELS.HUGGINGFACE.BILLING_PERSONAL')}</Radio>
              <Radio value="organization">{t('AI_MODELS.HUGGINGFACE.BILLING_ORGANIZATION')}</Radio>
            </RadioGroup>
            {(data.billingMode === 'organization' || billTo !== null) && (
              <div className="flex items-end gap-2">
                <Input
                  label={t('AI_MODELS.HUGGINGFACE.BILL_TO')}
                  value={pendingBillTo}
                  onChange={setBillTo}
                  size="sm"
                />
                <Button
                  size="sm"
                  variant="secondary"
                  isDisabled={busy || !pendingBillTo || pendingBillTo === data.billTo}
                  onPress={() => save({ billingMode: 'organization', billTo: pendingBillTo })}
                >
                  {t('common:ACTIONS.SAVE')}
                </Button>
              </div>
            )}
            <p className="text-xs text-[var(--color-text-secondary)]">
              {data.billingMode === 'organization' && data.billTo
                ? t('AI_MODELS.HUGGINGFACE.BILLING_IN_EFFECT_ORG', { org: data.billTo })
                : t('AI_MODELS.HUGGINGFACE.BILLING_IN_EFFECT_PERSONAL')}{' '}
              {t('AI_MODELS.HUGGINGFACE.BILLING_BY_DOWNSTREAM_UNKNOWN')}
            </p>
            {data.tokenCheck && !data.tokenCheck.ok && (
              <p className="text-xs text-danger" role="alert">
                {t('AI_MODELS.HUGGINGFACE.TOKEN_CHECK_FAILED', {
                  reason: data.tokenCheck.reason ?? '',
                })}
              </p>
            )}
          </section>

          {/* Recommendation */}
          <section aria-labelledby="hf-recommended" className="space-y-2">
            <h3
              id="hf-recommended"
              className="text-xs font-semibold uppercase text-[var(--color-text-secondary)]"
            >
              {t('AI_MODELS.HUGGINGFACE.RECOMMENDED')}
            </h3>
            <p className="text-xs text-[var(--color-text-secondary)]">
              {t('AI_MODELS.HUGGINGFACE.RECOMMENDED_DESC')}
            </p>
            <ul className="flex flex-wrap gap-2">
              {rec.downstreams.map((d) => (
                <li key={d.id} className="flex items-center gap-1 text-sm text-[var(--color-text)]">
                  <span>{d.company ?? d.id}</span>
                  <PostureBadge posture={d.trainsOnInput} />
                </li>
              ))}
            </ul>
            {rec.changedSinceApplied && (
              <p className="text-xs text-warning" role="status">
                {t('AI_MODELS.HUGGINGFACE.RECOMMENDATION_UPDATED', {
                  from: rec.appliedVersion ?? 0,
                  to: rec.version,
                })}
              </p>
            )}
            <Button
              size="sm"
              variant="secondary"
              isDisabled={busy || rec.appliedVersion === rec.version}
              onPress={() =>
                save(
                  {
                    useRecommended: rec.version,
                    // The companies listed above are what the admin agrees to here.
                    acceptPosture: rec.downstreams
                      .filter((d) => d.needsAcceptance)
                      .map((d) => d.id),
                  },
                  t('AI_MODELS.HUGGINGFACE.RECOMMENDED_APPLIED')
                )
              }
            >
              {rec.appliedVersion === rec.version
                ? t('AI_MODELS.HUGGINGFACE.RECOMMENDED_IN_USE')
                : t('AI_MODELS.HUGGINGFACE.USE_RECOMMENDED')}
            </Button>
          </section>

          {/* Downstreams with posture */}
          <section aria-labelledby="hf-downstreams" className="space-y-2">
            <h3
              id="hf-downstreams"
              className="text-xs font-semibold uppercase text-[var(--color-text-secondary)]"
            >
              {t('AI_MODELS.HUGGINGFACE.DOWNSTREAMS')}
            </h3>
            <ul className="divide-y divide-[var(--color-border)]">
              {data.downstreams.map((d) => (
                <li
                  key={d.id}
                  className="flex flex-wrap items-center gap-3 py-2"
                  data-testid={`hf-downstream-${d.id}`}
                >
                  <Switch
                    isSelected={d.allowed}
                    isDisabled={busy}
                    onChange={(on) => toggleDownstream(d, on)}
                    aria-label={t('AI_MODELS.HUGGINGFACE.ALLOW_DOWNSTREAM', {
                      name: d.company ?? d.id,
                    })}
                  />
                  <div className="min-w-0 flex-1">
                    <p className="text-sm text-[var(--color-text)]">
                      {d.company ?? d.id}{' '}
                      <span className="font-mono text-xs text-[var(--color-text-secondary)]">
                        {d.id}
                      </span>
                    </p>
                    {d.retention && (
                      <p className="text-xs text-[var(--color-text-secondary)]">{d.retention}</p>
                    )}
                  </div>
                  <PostureBadge posture={d.trainsOnInput} />
                  {d.needsAcceptance &&
                    (d.acceptance ? (
                      <>
                        <Badge variant="default">
                          {t('AI_MODELS.HUGGINGFACE.ACCEPTED_BY', { who: d.acceptance.acceptedBy })}
                        </Badge>
                        <Button
                          size="sm"
                          variant="ghost"
                          isDisabled={busy}
                          onPress={() => save({ revokePosture: [d.id] })}
                        >
                          {t('AI_MODELS.HUGGINGFACE.REVOKE')}
                        </Button>
                      </>
                    ) : (
                      <Badge variant="warning">{t('AI_MODELS.HUGGINGFACE.NEEDS_ACCEPTANCE')}</Badge>
                    ))}
                </li>
              ))}
            </ul>
          </section>

          {/* Model allowlist */}
          <section aria-labelledby="hf-models" className="space-y-2">
            <h3
              id="hf-models"
              className="text-xs font-semibold uppercase text-[var(--color-text-secondary)]"
            >
              {t('AI_MODELS.HUGGINGFACE.ALLOWED_MODELS')}
            </h3>
            <p className="text-xs text-[var(--color-text-secondary)]">
              {t('AI_MODELS.HUGGINGFACE.ALLOWED_MODELS_DESC', { reviewed: reviewed.size })}
            </p>
            <ul className="space-y-1">
              {data.allowedModels.map((repo) => (
                <li key={repo} className="flex items-center gap-2 text-sm">
                  <span className="font-mono">{repo}</span>
                  <HuggingFaceTrustBadge trust="unreviewed" />
                  <Button
                    size="sm"
                    variant="ghost"
                    isDisabled={busy}
                    onPress={() =>
                      save({ allowedModels: data.allowedModels.filter((m) => m !== repo) })
                    }
                  >
                    {t('common:ACTIONS.REMOVE')}
                  </Button>
                </li>
              ))}
            </ul>
            <div className="flex items-end gap-2">
              <Input
                label={t('AI_MODELS.HUGGINGFACE.ADD_MODEL')}
                placeholder="owner/model"
                value={newModel}
                onChange={setNewModel}
                size="sm"
              />
              <Button
                size="sm"
                variant="secondary"
                isDisabled={
                  busy ||
                  !REPO_ID.test(newModel.trim()) ||
                  reviewed.has(newModel.trim()) ||
                  data.allowedModels.includes(newModel.trim())
                }
                onPress={() => {
                  save({ allowedModels: [...data.allowedModels, newModel.trim()] });
                  setNewModel('');
                }}
              >
                {t('common:ACTIONS.ADD')}
              </Button>
            </div>
          </section>
        </div>
        <Dialog
          isOpen={confirming !== null}
          onClose={() => setConfirming(null)}
          size="sm"
          aria-label={t('AI_MODELS.HUGGINGFACE.ACCEPT_TITLE', {
            name: confirming?.company ?? confirming?.id ?? '',
          })}
        >
          {confirming && (
            <div className="space-y-4" data-testid="hf-accept-posture">
              <h2 className="text-lg font-semibold text-[var(--color-text)]">
                {t('AI_MODELS.HUGGINGFACE.ACCEPT_TITLE', {
                  name: confirming.company ?? confirming.id,
                })}
              </h2>
              <div className="flex items-center gap-2">
                <PostureBadge posture={confirming.trainsOnInput} />
              </div>
              <p className="text-sm text-[var(--color-text-secondary)]">
                {t(`AI_MODELS.HUGGINGFACE.ACCEPT_DESC_${confirming.trainsOnInput.toUpperCase()}`, {
                  name: confirming.company ?? confirming.id,
                })}
              </p>
              {confirming.retention && (
                <p className="text-sm text-[var(--color-text-secondary)]">{confirming.retention}</p>
              )}
              {confirming.sources.length > 0 && (
                <ul className="list-disc pl-5 text-xs">
                  {confirming.sources.map((src) => (
                    <li key={src}>
                      <a href={src} target="_blank" rel="noreferrer noopener" className="underline">
                        {src}
                      </a>
                    </li>
                  ))}
                </ul>
              )}
              <div className="flex justify-end gap-2">
                <Button variant="ghost" onPress={() => setConfirming(null)}>
                  {t('common:ACTIONS.CANCEL')}
                </Button>
                <Button variant="primary" onPress={confirmAcceptance} isPending={busy}>
                  {t('AI_MODELS.HUGGINGFACE.ACCEPT_AND_ALLOW')}
                </Button>
              </div>
            </div>
          )}
        </Dialog>
      </Surface.Body>
    </Surface>
  );
}

const trustClass: Record<HuggingFaceTrust, string> = {
  tested: 'border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-400',
  reviewed: 'border-sky-500/40 bg-sky-500/10 text-sky-700 dark:text-sky-400',
  unreviewed: 'border-slate-500/40 bg-slate-500/10 text-slate-700 dark:text-slate-300',
};

/** How a Hugging Face model got into the catalog. Text carries the meaning; colour is secondary. */
export function HuggingFaceTrustBadge({ trust }: { trust?: HuggingFaceTrust }) {
  const { t } = useI18n('workflows');
  if (!trust) return null;
  const key = trust.toUpperCase();
  return (
    <span
      className={`inline-flex shrink-0 items-center rounded border px-1.5 py-0.5 text-[10px] font-medium uppercase tracking-wide ${trustClass[trust]}`}
      title={t(`AI_MODELS.HUGGINGFACE.TRUST_${key}_HELP`)}
    >
      {t(`AI_MODELS.HUGGINGFACE.TRUST_${key}`)}
    </span>
  );
}
