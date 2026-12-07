/**
 * ConnectionTestResultPanel
 *
 * What the last connection test of this integration checked, in this session: the
 * probe that ran, each check with pass, fail or skipped, the reason in words, the
 * non-secret facts it learned and the latency. Not stored server-side; the audit
 * trail keeps the record.
 */

import { useI18n } from '@/i18n';
import { Surface, Badge, Chip } from '@/shared/components/ui/primitives';
import type { BadgeVariant } from '@/shared/components/ui/primitives/Badge';
import type { ConnectionCheckStatus, ConnectionTestResult } from '../types';
import { KNOWN_CHECKS, KNOWN_PROBES, connectionReasonText } from './connectionTestText';

const CHECK_VARIANT: Record<ConnectionCheckStatus, BadgeVariant> = {
  passed: 'success',
  failed: 'danger',
  skipped: 'default',
};

export function ConnectionTestResultPanel({ result }: { result: ConnectionTestResult }) {
  const { t } = useI18n(['integrations', 'common']);
  const passed = result.status === 'success';
  const probe = result.probe ?? 'default';
  const facts = result.facts ?? {};
  const factRows: { key: string; label: string; value: React.ReactNode }[] = [];
  if (facts.endpointHost) {
    factRows.push({
      key: 'endpoint',
      label: t('CONNECTION_TEST.FACTS.ENDPOINT_HOST'),
      value: facts.endpointHost,
    });
  }
  if (facts.tokenHost) {
    factRows.push({
      key: 'token',
      label: t('CONNECTION_TEST.FACTS.TOKEN_HOST'),
      value: facts.tokenHost,
    });
  }
  if (facts.serviceApiVersion) {
    factRows.push({
      key: 'version',
      label: t('CONNECTION_TEST.FACTS.SERVICE_API_VERSION'),
      value: facts.serviceApiVersion,
    });
  }
  if (facts.grantedScopes) {
    factRows.push({
      key: 'scopes',
      label: t('CONNECTION_TEST.FACTS.GRANTED_SCOPES'),
      value: (
        <span className="flex flex-wrap gap-1">
          {facts.grantedScopes.map((scope) => (
            <Chip key={scope} size="sm">
              {scope}
            </Chip>
          ))}
        </span>
      ),
    });
  }

  return (
    <Surface variant="panel" aria-label={t('CONNECTION_TEST.TITLE')}>
      <Surface.Header>
        <div className="flex items-center justify-between gap-3">
          <div>
            <h2 className="text-base font-semibold text-[var(--color-text)]">
              {t('CONNECTION_TEST.TITLE')}
            </h2>
            <p className="text-xs text-[var(--color-text-secondary)]">
              {KNOWN_PROBES.has(probe) ? t(`CONNECTION_TEST.PROBES.${probe.toUpperCase()}`) : probe}{' '}
              · {t('CONNECTION_TEST.LATENCY', { ms: Math.round(result.latencyMs) })}
            </p>
          </div>
          <Badge variant={passed ? 'success' : 'danger'}>
            {t(passed ? 'CONNECTION_TEST.PASSED' : 'CONNECTION_TEST.FAILED')}
          </Badge>
        </div>
      </Surface.Header>
      <Surface.Body className="space-y-4">
        <p className="text-sm text-[var(--color-text)]" data-testid="connection-test-reason">
          {connectionReasonText(t, result)}
        </p>
        {result.checks && result.checks.length > 0 && (
          <ul className="space-y-1" aria-label={t('CONNECTION_TEST.CHECKS_LABEL')}>
            {result.checks.map((check) => (
              <li key={check.name} className="flex items-center justify-between gap-3 text-sm">
                <span className="text-[var(--color-text)]">
                  {KNOWN_CHECKS.has(check.name)
                    ? t(`CONNECTION_TEST.CHECKS.${check.name.toUpperCase()}`)
                    : check.name}
                </span>
                <Badge variant={CHECK_VARIANT[check.status] ?? 'default'}>
                  {t(`CONNECTION_TEST.STATUS.${check.status.toUpperCase()}`)}
                </Badge>
              </li>
            ))}
          </ul>
        )}
        {factRows.length > 0 && (
          <dl className="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1 text-sm">
            {factRows.map((row) => (
              <div key={row.key} className="contents">
                <dt className="text-[var(--color-text-secondary)]">{row.label}</dt>
                <dd className="text-[var(--color-text)] font-mono text-xs">{row.value}</dd>
              </div>
            ))}
          </dl>
        )}
      </Surface.Body>
    </Surface>
  );
}
