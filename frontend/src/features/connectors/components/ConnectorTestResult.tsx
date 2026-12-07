/**
 * ConnectorTestResult Component
 *
 * Displays connectivity test results.
 */

import { Button, Chip, Surface } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { CheckCircle, XCircle, Signal } from 'lucide-react';
import { clsx } from 'clsx';
import { useTestConnectivity } from '../api';

export interface ConnectorTestResultProps {
  connectorId: string;
}

export function ConnectorTestResult({ connectorId }: ConnectorTestResultProps) {
  const { t } = useI18n(['settings', 'common']);
  const testMutation = useTestConnectivity();

  const handleTest = () => {
    testMutation.mutate(connectorId);
  };

  const result = testMutation.data;
  const allPassed =
    result && result.canListBucket && result.canReadObjects && result.eventBridgeConfigured;

  return (
    <Surface variant="card" className="p-4 space-y-3">
      <div className="flex items-center justify-between">
        <span className="text-sm font-medium text-text">{t('CONNECTORS.TEST_CONNECTIVITY')}</span>
        <Button size="sm" variant="ghost" onPress={handleTest} isPending={testMutation.isPending}>
          <Signal className="w-4 h-4 mr-1" />
          {testMutation.isPending
            ? t('CONNECTORS.TEST_RUNNING')
            : t('CONNECTORS.TEST_CONNECTIVITY')}
        </Button>
      </div>

      {result && (
        <div className="space-y-2">
          {allPassed && (
            <Chip size="sm" className="bg-status-success-bg text-status-success-text">
              <CheckCircle className="w-3 h-3 mr-1" />
              {t('CONNECTORS.TEST_PASSED')}
            </Chip>
          )}
          {result && !allPassed && (
            <Chip size="sm" className="bg-status-error-bg text-status-error-text">
              <XCircle className="w-3 h-3 mr-1" />
              {t('CONNECTORS.TEST_FAILED')}
            </Chip>
          )}

          <div className="grid grid-cols-2 gap-2 text-xs">
            {result.canAssumeRole !== undefined && (
              <TestCheck label={t('CONNECTORS.TEST_ASSUME_ROLE')} passed={result.canAssumeRole} />
            )}
            <TestCheck label={t('CONNECTORS.TEST_LIST_BUCKET')} passed={result.canListBucket} />
            <TestCheck label={t('CONNECTORS.TEST_READ_OBJECTS')} passed={result.canReadObjects} />
            <TestCheck
              label={t('CONNECTORS.TEST_EVENTBRIDGE')}
              passed={result.eventBridgeConfigured}
            />
          </div>
        </div>
      )}
    </Surface>
  );
}

function TestCheck({ label, passed }: { label: string; passed: boolean }) {
  return (
    <div className="flex items-center gap-1.5">
      {passed ? (
        <CheckCircle className="w-3.5 h-3.5 text-status-success-text" />
      ) : (
        <XCircle className="w-3.5 h-3.5 text-status-error-text" />
      )}
      <span className={clsx('text-xs', passed ? 'text-text' : 'text-status-error-text')}>
        {label}
      </span>
    </div>
  );
}
