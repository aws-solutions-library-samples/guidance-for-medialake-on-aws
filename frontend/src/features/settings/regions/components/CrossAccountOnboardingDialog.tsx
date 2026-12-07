/**
 * CrossAccountOnboardingDialog
 *
 * Multi-step dialog for cross-account onboarding:
 *   Step 1 — Enter target account ID, select regions, optional display name
 *   Step 2 — Show template download, CF Console URL, External ID
 *   Step 3 — Validate connection with TrustRoleArn and ExecutionRoleArn
 */

import { useState, useCallback } from 'react';
import { useI18n } from '@/i18n';
import { Dialog, Button, Input, Checkbox, CheckboxGroup } from '@/shared/components/ui/primitives';
import { useGenerateTemplate, useValidateTrust } from '../api';
import { logger } from '@/utils/logger';

// AWS Regions (reused from EnableRegionDialog)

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

type Step = 'account' | 'template' | 'validate';

interface TemplateData {
  registrationId: string;
  template: string;
  templateUrl: string;
  consoleUrl: string;
  externalId: string;
  mediaLakePrincipal: string;
  trustPolicy: string;
  expiresAt: string;
  stackVersion: string;
}

interface CrossAccountOnboardingDialogProps {
  isOpen: boolean;
  onClose: () => void;
}

// Component

export function CrossAccountOnboardingDialog({
  isOpen,
  onClose,
}: CrossAccountOnboardingDialogProps) {
  const { t } = useI18n('settings');
  const generateTemplate = useGenerateTemplate();
  const validateTrust = useValidateTrust();

  // Step state
  const [step, setStep] = useState<Step>('account');

  // Step 1 fields
  const [accountId, setAccountId] = useState('');
  const [selectedRegions, setSelectedRegions] = useState<string[]>([]);
  const [displayName, setDisplayName] = useState('');

  // Step 2 data
  const [templateData, setTemplateData] = useState<TemplateData | null>(null);

  // Step 3 fields
  const [trustRoleArn, setTrustRoleArn] = useState('');
  const [executionRoleArn, setExecutionRoleArn] = useState('');
  const [validationResult, setValidationResult] = useState<'success' | 'failed' | null>(null);

  const [error, setError] = useState<string | null>(null);

  const resetState = useCallback(() => {
    setStep('account');
    setAccountId('');
    setSelectedRegions([]);
    setDisplayName('');
    setTemplateData(null);
    setTrustRoleArn('');
    setExecutionRoleArn('');
    setValidationResult(null);
    setError(null);
  }, []);

  const handleClose = () => {
    resetState();
    onClose();
  };

  // Step 1 → Step 2: Generate template
  const handleGenerateTemplate = () => {
    setError(null);
    generateTemplate.mutate(
      {
        targetAccountId: accountId,
        regions: selectedRegions,
        displayName: displayName || undefined,
      },
      {
        onSuccess: (data) => {
          logger.info('[CrossAccountOnboarding] Template generated', {
            accountId,
            regions: selectedRegions,
          });
          setTemplateData({
            registrationId: data.registrationId || '',
            template: data.template || '',
            templateUrl: data.templateUrl,
            consoleUrl: data.consoleUrl,
            externalId: data.externalId,
            mediaLakePrincipal: data.mediaLakePrincipal || '',
            trustPolicy: data.trustPolicy || '',
            expiresAt: data.expiresAt,
            stackVersion: data.stackVersion,
          });
          setStep('template');
        },
        onError: (err) => {
          logger.error('[CrossAccountOnboarding] Template generation failed', { error: err });
          setError(err.message);
        },
      }
    );
  };

  // Step 3: Validate trust
  const handleValidate = () => {
    setError(null);
    setValidationResult(null);
    validateTrust.mutate(
      { trustRoleArn, executionRoleArn, registrationId: templateData?.registrationId },
      {
        onSuccess: () => {
          logger.info('[CrossAccountOnboarding] Trust validated', { accountId });
          setValidationResult('success');
        },
        onError: (err) => {
          logger.error('[CrossAccountOnboarding] Trust validation failed', { error: err });
          setValidationResult('failed');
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
      logger.warn('[CrossAccountOnboarding] Clipboard write failed');
    }
  };

  const handleCopyText = async (value: string) => {
    if (!value) return;
    try {
      await navigator.clipboard.writeText(value);
    } catch {
      logger.warn('[CrossAccountOnboarding] Clipboard write failed');
    }
  };

  const isAccountValid = /^\d{12}$/.test(accountId) && selectedRegions.length > 0;

  return (
    <Dialog isOpen={isOpen} onClose={handleClose} size="lg">
      <h2 className="text-lg font-semibold text-[var(--color-text)]">
        {t('REGIONS.CROSS_ACCOUNT.TITLE')}
      </h2>
      <p className="mt-1 text-sm text-[var(--color-text-secondary)]">
        {t('REGIONS.CROSS_ACCOUNT.DESC')}
      </p>

      {/* Step indicators */}
      <div className="flex gap-2 mt-4 mb-6" role="list" aria-label="Steps">
        {(['account', 'template', 'validate'] as const).map((s, i) => {
          const stepKeys = [
            'REGIONS.CROSS_ACCOUNT.STEP_ACCOUNT',
            'REGIONS.CROSS_ACCOUNT.STEP_TEMPLATE',
            'REGIONS.CROSS_ACCOUNT.STEP_VALIDATE',
          ] as const;
          const isActive = s === step;
          const isPast =
            (s === 'account' && (step === 'template' || step === 'validate')) ||
            (s === 'template' && step === 'validate');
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

      {/* Step 1: Account Details */}
      {step === 'account' && (
        <div className="space-y-4">
          <div>
            <Input
              label={t('REGIONS.CROSS_ACCOUNT.FIELD_ACCOUNT_ID')}
              placeholder={t('REGIONS.CROSS_ACCOUNT.FIELD_ACCOUNT_ID_PLACEHOLDER')}
              value={accountId}
              onChange={setAccountId}
            />
            <p className="mt-1 text-xs text-[var(--color-text-secondary)]">
              {t('REGIONS.CROSS_ACCOUNT.FIELD_ACCOUNT_ID_HELP')}
            </p>
          </div>

          <CheckboxGroup
            label={t('REGIONS.CROSS_ACCOUNT.FIELD_REGIONS')}
            value={selectedRegions}
            onChange={setSelectedRegions}
          >
            <div className="grid grid-cols-2 gap-2 mt-1">
              {AWS_REGIONS.map((r) => (
                <Checkbox key={r.id} value={r.id}>
                  <span className="text-sm">{r.label}</span>
                </Checkbox>
              ))}
            </div>
          </CheckboxGroup>

          <Input
            label={t('REGIONS.CROSS_ACCOUNT.FIELD_DISPLAY_NAME')}
            placeholder={t('REGIONS.CROSS_ACCOUNT.FIELD_DISPLAY_NAME_PLACEHOLDER')}
            value={displayName}
            onChange={setDisplayName}
          />

          {error && <p className="text-sm text-danger">{error}</p>}
        </div>
      )}

      {/* Step 2: Template Ready */}
      {step === 'template' && templateData && (
        <div className="space-y-4">
          <div className="p-4 rounded-lg bg-success/10 border border-success/20">
            <p className="font-medium text-success">{t('REGIONS.CROSS_ACCOUNT.TEMPLATE_READY')}</p>
            <p className="text-sm text-[var(--color-text-secondary)] mt-1">
              {t('REGIONS.CROSS_ACCOUNT.TEMPLATE_DESC')}
            </p>
          </div>

          <div className="flex gap-2">
            <Button
              variant="primary"
              size="sm"
              onPress={() => {
                if (templateData.templateUrl) {
                  const a = document.createElement('a');
                  a.href = templateData.templateUrl;
                  a.download = 'medialake-cross-account-template.yaml';
                  document.body.appendChild(a);
                  a.click();
                  document.body.removeChild(a);
                } else if (templateData.template) {
                  const blob = new Blob([templateData.template], { type: 'application/json' });
                  const url = URL.createObjectURL(blob);
                  const a = document.createElement('a');
                  a.href = url;
                  a.download = 'medialake-cross-account-template.json';
                  document.body.appendChild(a);
                  a.click();
                  document.body.removeChild(a);
                  URL.revokeObjectURL(url);
                }
              }}
              isDisabled={!templateData.templateUrl && !templateData.template}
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

          {templateData.mediaLakePrincipal && (
            <div className="p-3 rounded-lg bg-surface-raised-bg border border-surface-raised-border">
              <div className="flex items-center justify-between">
                <div className="min-w-0">
                  <p className="text-xs text-[var(--color-text-secondary)]">
                    {t('REGIONS.CROSS_ACCOUNT.PRINCIPAL')}
                  </p>
                  <p className="font-mono text-sm text-[var(--color-text)] truncate">
                    {templateData.mediaLakePrincipal}
                  </p>
                  <p className="text-xs text-[var(--color-text-secondary)] mt-1">
                    {t('REGIONS.CROSS_ACCOUNT.PRINCIPAL_HELP')}
                  </p>
                </div>
                <Button
                  variant="ghost"
                  size="sm"
                  onPress={() => void handleCopyText(templateData.mediaLakePrincipal)}
                >
                  {t('REGIONS.CROSS_ACCOUNT.COPY_PRINCIPAL')}
                </Button>
              </div>
            </div>
          )}

          {templateData.trustPolicy && (
            <div className="p-3 rounded-lg bg-surface-raised-bg border border-surface-raised-border">
              <div className="flex items-center justify-between mb-2">
                <p className="text-xs text-[var(--color-text-secondary)]">
                  {t('REGIONS.CROSS_ACCOUNT.TRUST_POLICY')}
                </p>
                <Button
                  variant="ghost"
                  size="sm"
                  onPress={() => void handleCopyText(templateData.trustPolicy)}
                >
                  {t('REGIONS.CROSS_ACCOUNT.COPY_TRUST_POLICY')}
                </Button>
              </div>
              <pre className="font-mono text-xs text-[var(--color-text)] overflow-x-auto whitespace-pre">
                {templateData.trustPolicy}
              </pre>
              <p className="text-xs text-[var(--color-text-secondary)] mt-1">
                {t('REGIONS.CROSS_ACCOUNT.TRUST_POLICY_HELP')}
              </p>
            </div>
          )}

          <div className="flex items-center gap-3 text-xs text-[var(--color-text-secondary)]">
            <span>
              {t('REGIONS.CROSS_ACCOUNT.STACK_VERSION', {
                version: templateData.stackVersion,
              })}
            </span>
          </div>
        </div>
      )}

      {/* Step 3: Validate Connection */}
      {step === 'validate' && (
        <div className="space-y-4">
          <p className="text-sm text-[var(--color-text-secondary)]">
            {t('REGIONS.CROSS_ACCOUNT.VALIDATE_DESC')}
          </p>

          <Input
            label={t('REGIONS.CROSS_ACCOUNT.FIELD_TRUST_ROLE_ARN')}
            placeholder={t('REGIONS.CROSS_ACCOUNT.FIELD_TRUST_ROLE_ARN_PLACEHOLDER')}
            value={trustRoleArn}
            onChange={setTrustRoleArn}
          />

          <Input
            label={t('REGIONS.CROSS_ACCOUNT.FIELD_EXECUTION_ROLE_ARN')}
            placeholder={t('REGIONS.CROSS_ACCOUNT.FIELD_EXECUTION_ROLE_ARN_PLACEHOLDER')}
            value={executionRoleArn}
            onChange={setExecutionRoleArn}
          />

          {validationResult === 'success' && (
            <div className="p-3 rounded-lg bg-success/10 border border-success/20">
              <p className="text-sm text-success">
                {t('REGIONS.CROSS_ACCOUNT.VALIDATION_SUCCESS')}
              </p>
            </div>
          )}

          {validationResult === 'failed' && (
            <div className="p-3 rounded-lg bg-danger/10 border border-danger/20">
              <p className="text-sm text-danger">{t('REGIONS.CROSS_ACCOUNT.VALIDATION_FAILED')}</p>
              {error && <p className="text-xs text-danger/80 mt-1">{error}</p>}
            </div>
          )}
        </div>
      )}

      {/* Footer */}
      <div className="flex justify-between pt-6">
        <div>
          {step !== 'account' && validationResult !== 'success' && (
            <Button
              variant="ghost"
              onPress={() => setStep(step === 'validate' ? 'template' : 'account')}
            >
              {t('REGIONS.CROSS_ACCOUNT.BACK')}
            </Button>
          )}
        </div>
        <div className="flex gap-2">
          <Button variant="ghost" onPress={handleClose}>
            {validationResult === 'success'
              ? t('REGIONS.CROSS_ACCOUNT.DONE')
              : t('common:ACTIONS.CANCEL')}
          </Button>

          {step === 'account' && (
            <Button
              variant="primary"
              onPress={handleGenerateTemplate}
              isDisabled={!isAccountValid || generateTemplate.isPending}
            >
              {generateTemplate.isPending
                ? t('REGIONS.CROSS_ACCOUNT.GENERATING')
                : t('REGIONS.CROSS_ACCOUNT.GENERATE_TEMPLATE')}
            </Button>
          )}

          {step === 'template' && (
            <Button variant="primary" onPress={() => setStep('validate')}>
              {t('REGIONS.CROSS_ACCOUNT.NEXT')}
            </Button>
          )}

          {step === 'validate' && validationResult !== 'success' && (
            <Button
              variant="primary"
              onPress={handleValidate}
              isDisabled={!trustRoleArn || !executionRoleArn || validateTrust.isPending}
            >
              {validateTrust.isPending
                ? t('REGIONS.CROSS_ACCOUNT.VALIDATING')
                : t('REGIONS.CROSS_ACCOUNT.VALIDATE_CONNECTION')}
            </Button>
          )}
        </div>
      </div>
    </Dialog>
  );
}
