/**
 * UpdateRegionsDialog
 *
 * Dialog for updating regions on an existing cross-account integration.
 * Shows current regions pre-checked, allows adding/removing regions,
 * then regenerates the CF template for download.
 */

import { useState, useCallback } from 'react';
import { useI18n } from '@/i18n';
import {
  Dialog,
  Button,
  Checkbox,
  CheckboxGroup,
  Spinner,
} from '@/shared/components/ui/primitives';
import { useRegistration, useUpdateRegionsTemplate } from '../api';
import { logger } from '@/utils/logger';

// AWS Regions

const AWS_REGIONS = [
  { id: 'us-east-1', label: 'US East (N. Virginia)' },
  { id: 'us-east-2', label: 'US East (Ohio)' },
  { id: 'us-west-1', label: 'US West (N. California)' },
  { id: 'us-west-2', label: 'US West (Oregon)' },
  { id: 'eu-west-1', label: 'EU (Ireland)' },
  { id: 'eu-west-2', label: 'EU (London)' },
  { id: 'eu-west-3', label: 'EU (Paris)' },
  { id: 'eu-central-1', label: 'EU (Frankfurt)' },
  { id: 'eu-north-1', label: 'EU (Stockholm)' },
  { id: 'ap-southeast-1', label: 'Asia Pacific (Singapore)' },
  { id: 'ap-southeast-2', label: 'Asia Pacific (Sydney)' },
  { id: 'ap-northeast-1', label: 'Asia Pacific (Tokyo)' },
  { id: 'ap-northeast-2', label: 'Asia Pacific (Seoul)' },
  { id: 'ap-south-1', label: 'Asia Pacific (Mumbai)' },
  { id: 'sa-east-1', label: 'South America (São Paulo)' },
  { id: 'ca-central-1', label: 'Canada (Central)' },
] as const;

// Types

type Step = 'regions' | 'template';

interface TemplateData {
  templateUrl: string;
  consoleUrl: string;
  externalId: string;
  expiresAt: string;
  stackVersion: string;
}

interface UpdateRegionsDialogProps {
  isOpen: boolean;
  onClose: () => void;
  accountId: string;
  displayName: string;
}

// Component

export function UpdateRegionsDialog({
  isOpen,
  onClose,
  accountId,
  displayName,
}: UpdateRegionsDialogProps) {
  const { t } = useI18n('settings');
  const { data: registration, isLoading: isLoadingRegistration } = useRegistration(
    isOpen ? accountId : null
  );
  const updateTemplate = useUpdateRegionsTemplate();

  const [step, setStep] = useState<Step>('regions');
  const [selectedRegions, setSelectedRegions] = useState<string[]>([]);
  const [templateData, setTemplateData] = useState<TemplateData | null>(null);
  const [error, setError] = useState<string | null>(null);

  // Sync selected regions when registration data changes (React-approved render-time state adjustment)
  const [prevRegionsKey, setPrevRegionsKey] = useState<string | null>(null);
  const regionsKey = registration?.regions?.join(',') ?? null;
  if (regionsKey !== null && regionsKey !== prevRegionsKey) {
    setPrevRegionsKey(regionsKey);
    setSelectedRegions(registration!.regions);
  }

  const resetState = useCallback(() => {
    setStep('regions');
    setSelectedRegions(registration?.regions ?? []);
    setTemplateData(null);
    setError(null);
  }, [registration?.regions]);

  const handleClose = () => {
    resetState();
    onClose();
  };

  const handleUpdateTemplate = () => {
    if (!registration) return;
    setError(null);
    updateTemplate.mutate(
      {
        registrationId: registration.registrationId,
        regions: selectedRegions,
      },
      {
        onSuccess: (data) => {
          logger.info('[UpdateRegions] Template regenerated', {
            accountId,
            regions: selectedRegions,
          });
          setTemplateData({
            templateUrl: data.templateUrl,
            consoleUrl: data.consoleUrl,
            externalId: data.externalId,
            expiresAt: data.expiresAt,
            stackVersion: data.stackVersion,
          });
          setStep('template');
        },
        onError: (err) => {
          logger.error('[UpdateRegions] Template update failed', { error: err });
          setError(err.message);
        },
      }
    );
  };

  const handleCopyExternalId = async () => {
    if (!templateData) return;
    try {
      await navigator.clipboard.writeText(templateData.externalId);
    } catch {
      logger.warn('[UpdateRegions] Clipboard write failed');
    }
  };

  const hasChanges =
    registration &&
    (selectedRegions.length !== registration.regions.length ||
      selectedRegions.some((r) => !registration.regions.includes(r)));

  return (
    <Dialog isOpen={isOpen} onClose={handleClose} size="lg">
      <h2 className="text-lg font-semibold text-[var(--color-text)]">
        {t('REGIONS.CROSS_ACCOUNT.UPDATE_REGIONS_TITLE')}
      </h2>
      <p className="mt-1 text-sm text-[var(--color-text-secondary)]">
        {t('REGIONS.CROSS_ACCOUNT.UPDATE_REGIONS_DESC', { account: displayName || accountId })}
      </p>

      {/* Step indicators */}
      <div className="flex gap-2 mt-4 mb-6" role="list" aria-label="Steps">
        {(['regions', 'template'] as const).map((s, i) => {
          const stepKeys = [
            'REGIONS.CROSS_ACCOUNT.STEP_SELECT_REGIONS',
            'REGIONS.CROSS_ACCOUNT.STEP_TEMPLATE',
          ] as const;
          const isActive = s === step;
          const isPast = s === 'regions' && step === 'template';
          return (
            <div
              key={s}
              role="listitem"
              className={`flex items-center gap-1.5 text-xs font-medium ${
                isActive
                  ? 'text-[var(--color-primary)]'
                  : isPast
                    ? 'text-success'
                    : 'text-[var(--color-text-secondary)]'
              }`}
            >
              <span
                className={`inline-flex items-center justify-center w-5 h-5 rounded-full text-[10px] ${
                  isActive
                    ? 'bg-[var(--color-primary)] text-[var(--color-text-on-primary)]'
                    : isPast
                      ? 'bg-success text-[var(--color-text-on-primary)]'
                      : 'bg-surface-raised-bg text-[var(--color-text-secondary)]'
                }`}
              >
                {isPast ? '✓' : i + 1}
              </span>
              {t(stepKeys[i])}
            </div>
          );
        })}
      </div>

      {/* Loading state */}
      {isLoadingRegistration && (
        <div className="flex items-center justify-center py-12">
          <Spinner size="lg" label={t('REGIONS.LOADING')} />
        </div>
      )}

      {/* Step 1: Select Regions */}
      {!isLoadingRegistration && step === 'regions' && (
        <div className="space-y-4">
          {registration && (
            <div className="p-3 rounded-lg bg-surface-raised-bg border border-surface-raised-border">
              <p className="text-xs text-[var(--color-text-secondary)]">
                {t('REGIONS.CROSS_ACCOUNT.CURRENT_ACCOUNT')}
              </p>
              <p className="font-mono text-sm text-[var(--color-text)]">
                {registration.targetAccountId}
              </p>
            </div>
          )}

          <CheckboxGroup
            label={t('REGIONS.CROSS_ACCOUNT.FIELD_REGIONS')}
            value={selectedRegions}
            onChange={setSelectedRegions}
          >
            <div className="grid grid-cols-2 gap-2 mt-1">
              {AWS_REGIONS.map((r) => (
                <Checkbox key={r.id} value={r.id}>
                  <span className="text-sm">
                    {r.label}
                    {registration?.regions.includes(r.id) && (
                      <span className="ml-1 text-xs text-[var(--color-text-secondary)]">
                        ({t('REGIONS.CROSS_ACCOUNT.CURRENT_LABEL')})
                      </span>
                    )}
                  </span>
                </Checkbox>
              ))}
            </div>
          </CheckboxGroup>

          {error && <p className="text-sm text-danger">{error}</p>}
        </div>
      )}

      {/* Step 2: Template Ready */}
      {step === 'template' && templateData && (
        <div className="space-y-4">
          <div className="p-4 rounded-lg bg-success/10 border border-success/20">
            <p className="font-medium text-success">
              {t('REGIONS.CROSS_ACCOUNT.UPDATED_TEMPLATE_READY')}
            </p>
            <p className="text-sm text-[var(--color-text-secondary)] mt-1">
              {t('REGIONS.CROSS_ACCOUNT.UPDATED_TEMPLATE_DESC')}
            </p>
          </div>

          <div className="flex gap-2">
            <Button
              variant="primary"
              size="sm"
              onPress={() => {
                if (!templateData.templateUrl) return;
                const a = document.createElement('a');
                a.href = templateData.templateUrl;
                a.download = 'medialake-cross-account-template.yaml';
                document.body.appendChild(a);
                a.click();
                document.body.removeChild(a);
              }}
              isDisabled={!templateData.templateUrl}
            >
              {t('REGIONS.CROSS_ACCOUNT.DOWNLOAD_TEMPLATE')}
            </Button>
            <Button
              variant="ghost"
              size="sm"
              onPress={() => {
                if (!templateData.consoleUrl) return;
                window.open(templateData.consoleUrl, '_blank', 'noopener,noreferrer');
              }}
              isDisabled={!templateData.consoleUrl}
            >
              {t('REGIONS.CROSS_ACCOUNT.OPEN_CF_CONSOLE')}
            </Button>
          </div>

          <div className="p-3 rounded-lg bg-surface-raised-bg border border-surface-raised-border">
            <div className="flex items-center justify-between">
              <div>
                <p className="text-xs text-[var(--color-text-secondary)]">
                  {t('REGIONS.CROSS_ACCOUNT.EXTERNAL_ID')}
                </p>
                <p className="font-mono text-sm text-[var(--color-text)]">
                  {templateData.externalId}
                </p>
              </div>
              <Button variant="ghost" size="sm" onPress={handleCopyExternalId}>
                {t('REGIONS.CROSS_ACCOUNT.COPY_EXTERNAL_ID')}
              </Button>
            </div>
          </div>

          <div className="flex items-center gap-3 text-xs text-[var(--color-text-secondary)]">
            <span>
              {t('REGIONS.CROSS_ACCOUNT.STACK_VERSION', {
                version: templateData.stackVersion,
              })}
            </span>
          </div>
        </div>
      )}

      {/* Footer */}
      <div className="flex justify-between pt-6">
        <div>
          {step === 'template' && (
            <Button variant="ghost" onPress={() => setStep('regions')}>
              {t('REGIONS.CROSS_ACCOUNT.BACK')}
            </Button>
          )}
        </div>
        <div className="flex gap-2">
          <Button variant="ghost" onPress={handleClose}>
            {step === 'template' ? t('REGIONS.CROSS_ACCOUNT.DONE') : t('common:ACTIONS.CANCEL')}
          </Button>

          {step === 'regions' && (
            <Button
              variant="primary"
              onPress={handleUpdateTemplate}
              isDisabled={
                !registration ||
                selectedRegions.length === 0 ||
                !hasChanges ||
                updateTemplate.isPending
              }
            >
              {updateTemplate.isPending
                ? t('REGIONS.CROSS_ACCOUNT.GENERATING')
                : t('REGIONS.CROSS_ACCOUNT.UPDATE_AND_DOWNLOAD')}
            </Button>
          )}
        </div>
      </div>
    </Dialog>
  );
}
