/**
 * The tenant's own feature policy: the three
 * reference-library switches and the cost-confirmation setting. Reads and writes
 * `config/policy`, which every user of the tenant can read, so a flag an admin turns
 * on here reaches the people it is for.
 */

import { useState } from 'react';
import { useI18n } from '@/i18n';
import { Button, Input, Surface, Switch, toast } from '@/shared/components/ui/primitives';
import { useTenantPolicy, useUpdateTenantPolicy } from '../api/configHooks';
import type { LibraryFeatureFlags } from '../types/config.types';

const LIBRARY_FLAGS: (keyof LibraryFeatureFlags)[] = [
  'voiceLibrary',
  'characterLibrary',
  'styleLibrary',
];

export function TenantPolicyCard({ canEdit }: { canEdit: boolean }) {
  const { t } = useI18n(['settings', 'common']);
  const { data: policy, isLoading, isError } = useTenantPolicy();
  const update = useUpdateTenantPolicy();
  const [threshold, setThreshold] = useState<string | null>(null);

  const save = (input: Parameters<typeof update.mutate>[0]) =>
    update.mutate(input, {
      onSuccess: () => toast.success(t('TENANT_POLICY.SAVED')),
      onError: () => toast.error(t('TENANT_POLICY.SAVE_FAILED')),
    });

  return (
    <Surface variant="card" data-testid="tenant-policy-card">
      <Surface.Header>
        <h2 className="text-sm font-medium text-text">{t('TENANT_POLICY.TITLE')}</h2>
      </Surface.Header>
      <Surface.Body>
        <p className="mb-3 text-xs text-text-secondary">{t('TENANT_POLICY.HELP')}</p>
        {isLoading ? (
          <p className="text-sm text-text-secondary">{t('common:STATUS.LOADING')}</p>
        ) : isError || !policy ? (
          <p className="rounded-md bg-status-warning-bg px-3 py-2 text-sm text-status-warning-text">
            {t('TENANT_POLICY.UNAVAILABLE')}
          </p>
        ) : (
          <div className="space-y-4">
            <ul className="space-y-2">
              {LIBRARY_FLAGS.map((flag) => (
                <li key={flag} className="flex items-center justify-between py-1">
                  <div>
                    <span className="text-sm text-text">
                      {t(`TENANT_POLICY.${flag.toUpperCase()}`)}
                    </span>
                    <p className="text-xs text-text-secondary">
                      {t(`TENANT_POLICY.${flag.toUpperCase()}_HELP`)}
                    </p>
                  </div>
                  <Switch
                    isSelected={policy.featureFlags[flag]}
                    isDisabled={!canEdit || update.isPending}
                    onChange={(next) => save({ featureFlags: { [flag]: next } })}
                    aria-label={t(`TENANT_POLICY.${flag.toUpperCase()}`)}
                  />
                </li>
              ))}
            </ul>
            <div className="flex flex-wrap items-end justify-between gap-3 border-t border-border pt-3">
              <div>
                <span className="text-sm text-text">{t('TENANT_POLICY.COST_CONFIRMATION')}</span>
                <p className="text-xs text-text-secondary">
                  {t('TENANT_POLICY.COST_CONFIRMATION_HELP')}
                </p>
              </div>
              <Switch
                isSelected={policy.costConfirmation.enabled}
                isDisabled={!canEdit || update.isPending}
                onChange={(enabled) => save({ costConfirmation: { enabled } })}
                aria-label={t('TENANT_POLICY.COST_CONFIRMATION')}
              />
            </div>
            <form
              className="flex items-end gap-2"
              onSubmit={(e) => {
                e.preventDefault();
                const value = Number(threshold ?? policy.costConfirmation.thresholdUsd);
                if (Number.isFinite(value) && value >= 0)
                  save({ costConfirmation: { thresholdUsd: value } });
                setThreshold(null);
              }}
            >
              <Input
                label={t('TENANT_POLICY.THRESHOLD')}
                type="number"
                size="sm"
                isDisabled={!canEdit || !policy.costConfirmation.enabled}
                value={threshold ?? String(policy.costConfirmation.thresholdUsd)}
                onChange={setThreshold}
              />
              <Button
                type="submit"
                size="sm"
                variant="secondary"
                isDisabled={!canEdit || threshold === null || update.isPending}
              >
                {t('common:ACTIONS.SAVE')}
              </Button>
            </form>
          </div>
        )}
      </Surface.Body>
    </Surface>
  );
}
