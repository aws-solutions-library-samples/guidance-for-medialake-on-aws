/**
 * IntegrationsPage
 *
 * Integrations console at /workflows/integrations (Workflows › Library):
 * a filterable list plus a detail view with the full credential lifecycle —
 * connection test (the provider's probe and what it checked), rotate, edit,
 * delete, and the audit trail.
 *
 * `?integration=<id>` opens that integration's detail (where Connect / Reconnect is), so a
 * notice about a lost sign-in can link straight to it.
 */

import { useMemo, useState } from 'react';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { useI18n } from '@/i18n';
import {
  Surface,
  Button,
  Tabs,
  TabList,
  Tab,
  TabPanel,
  Badge,
  Dialog,
} from '@/shared/components/ui/primitives';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { Plus, Plug, RotateCw, Trash2, Pencil, LogIn } from 'lucide-react';
import { IntegrationsTable } from './IntegrationsTable';
import {
  IntegrationFilterBar,
  EMPTY_FILTERS,
  type IntegrationFilterValues,
} from './IntegrationFilterBar';
import { IntegrationAuditTrail } from './IntegrationAuditTrail';
import { RotationBadge } from './RotationBadge';
import { ConnectionTestResultPanel } from './ConnectionTestResultPanel';
import { connectionReasonText } from './connectionTestText';
import {
  CreateIntegrationDialog,
  RotateCredentialsDialog,
  EditIntegrationDialog,
} from '@/shared/components/integrations';
import {
  useTestConnection,
  useDeleteIntegration,
  useIntegration,
  useStartOAuthSignIn,
} from '../api';
import { toast } from '@/shared/toast';
import type { ConnectionTestResult, Integration, IntegrationFilters } from '../types';
import type { BadgeVariant } from '@/shared/components/ui/primitives/Badge';

// Helpers

function getHealthVariant(health: string): BadgeVariant {
  switch (health) {
    case 'healthy':
      return 'success';
    case 'degraded':
      return 'warning';
    case 'error':
      return 'danger';
    default:
      return 'default';
  }
}

// Component

export interface IntegrationsPageProps {
  /** The integration to open (`?integration=<id>`); its detail is read by id. */
  integrationId?: string;
  /** Called with the integration opened, or null on Back, so the address can follow. */
  onIntegrationChange?: (integrationId: string | null) => void;
}

export function IntegrationsPage({
  integrationId,
  onIntegrationChange,
}: IntegrationsPageProps = {}) {
  const { t } = useI18n(['integrations', 'common']);

  const [selectedIntegration, setSelectedIntegration] = useState<Integration | null>(null);
  // Back from the linked integration: the list, even while the address still names it.
  const [linkDismissed, setLinkDismissed] = useState(false);
  const [createOpen, setCreateOpen] = useState(false);
  const [filters, setFilters] = useState<IntegrationFilterValues>(EMPTY_FILTERS);
  const linkedId = linkDismissed ? null : (integrationId ?? null);
  const linkedQuery = useIntegration(linkedId);
  const linked = linkedId ? (linkedQuery?.data ?? null) : null;
  const shown = selectedIntegration ?? linked;

  const handleSelect = (integration: Integration) => {
    setSelectedIntegration(integration);
    onIntegrationChange?.(integration.integrationId);
  };
  const handleBack = () => {
    setSelectedIntegration(null);
    setLinkDismissed(true);
    onIntegrationChange?.(null);
  };

  // Type/status go to the API; the free-text search is applied client-side by the
  // table (the list endpoint has no name query).
  const apiFilters = useMemo<IntegrationFilters>(() => {
    const next: IntegrationFilters = {};
    if (filters.type !== 'all') next.type = filters.type;
    if (filters.status !== 'all') next.status = filters.status;
    return next;
  }, [filters.type, filters.status]);

  return (
    <QueryErrorResetBoundary>
      {({ reset }) => (
        <FeatureErrorBoundary feature="Integrations" onReset={reset}>
          <div className="mx-auto max-w-screen-2xl px-6 py-6 space-y-6">
            {shown && <IntegrationDetail integration={shown} onBack={handleBack} t={t} />}

            {!shown && (
              <Surface variant="panel">
                <Surface.Header>
                  <div className="flex items-center justify-between">
                    <div>
                      <h1 className="text-2xl font-semibold text-[var(--color-text)]">
                        {t('TITLE')}
                      </h1>
                      <p className="text-sm text-[var(--color-text-secondary)] mt-1">{t('DESC')}</p>
                    </div>
                    <Button
                      variant="primary"
                      size="sm"
                      onPress={() => setCreateOpen(true)}
                      data-onboarding="integrations-create"
                    >
                      <Plus className="w-4 h-4 mr-1" />
                      {t('ACTIONS.CREATE')}
                    </Button>
                  </div>
                </Surface.Header>
                <Surface.Body className="p-0">
                  <IntegrationFilterBar value={filters} onChange={setFilters} />
                  <IntegrationsTable
                    filters={apiFilters}
                    search={filters.search}
                    onSelect={handleSelect}
                  />
                </Surface.Body>
              </Surface>
            )}
          </div>

          <CreateIntegrationDialog isOpen={createOpen} onClose={() => setCreateOpen(false)} />
        </FeatureErrorBoundary>
      )}
    </QueryErrorResetBoundary>
  );
}

// Detail

function IntegrationDetail({
  integration,
  onBack,
  t,
}: {
  integration: Integration;
  onBack: () => void;
  t: (key: string, options?: Record<string, unknown>) => string;
}) {
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [rotateOpen, setRotateOpen] = useState(false);
  const [editOpen, setEditOpen] = useState(false);
  const [inUseDetails, setInUseDetails] = useState<{ id: string; name: string }[] | null>(null);
  const [testResult, setTestResult] = useState<ConnectionTestResult | null>(null);

  const deleteIntegration = useDeleteIntegration();
  const testConnection = useTestConnection();
  const startSignIn = useStartOAuthSignIn();

  // The row captured at selection time goes stale the moment an edit or rotation
  // succeeds, so re-read the record and prefer the fresh copy. Without this the
  // detail view kept showing the previous display name and secret version until the
  // user navigated away and back.
  const { data: fresh } = useIntegration(integration.integrationId);
  const current = fresh ?? integration;

  const healthKey = current.health.status.toUpperCase();
  const statusKey = current.status.toUpperCase();
  const typeKey = current.type.toUpperCase();
  const authKey = current.authMethod.toUpperCase();
  const isOAuth = current.authMethod === 'oauth2_authorization_code';
  const authorization = current.oauthState?.authorizationStatus;
  const connected = authorization === 'authorized';
  const lost = !!authorization && authorization !== 'authorized' && authorization !== 'pending';

  const handleTestConnection = () => {
    testConnection.mutate(
      { id: integration.integrationId },
      {
        // The panel says what the provider's probe checked; the toast is the short
        // verdict. A provider without a probe only proves the secret is readable,
        // and its success toast says so.
        onSuccess: (result) => {
          setTestResult(result);
          if (result.status !== 'success') {
            toast.error(connectionReasonText(t, result));
          } else if ((result.probe ?? 'default') === 'default') {
            toast.success(t('TOAST.CHECK_ACCESS_SUCCESS'));
          } else {
            toast.success(t('TOAST.TEST_SUCCESS'));
          }
        },
        onError: () => toast.error(t('ERRORS.CHECK_ACCESS_FAILED')),
      }
    );
  };

  // The provider's own sign-in page takes over the tab; it returns to the callback page.
  const handleConnect = () => {
    startSignIn.mutate(
      { id: integration.integrationId },
      {
        onSuccess: ({ authorizeUrl }) => {
          if (new URL(authorizeUrl).protocol !== 'https:') {
            toast.error(t('ERRORS.CONNECT_FAILED'));
            return;
          }
          window.location.assign(authorizeUrl);
        },
        onError: () => toast.error(t('ERRORS.CONNECT_FAILED')),
      }
    );
  };

  const handleDelete = () => {
    setInUseDetails(null);
    deleteIntegration.mutate(integration.integrationId, {
      onSuccess: () => {
        toast.success(t('TOAST.DELETE_SUCCESS'));
        onBack();
      },
      onError: (error: unknown) => {
        const err = error as {
          response?: {
            data?: { error?: { code?: string; details?: { id: string; name: string }[] } };
          };
        };
        const apiError = err?.response?.data?.error;
        if (apiError?.code === 'INTEGRATION_IN_USE' && apiError?.details) {
          setInUseDetails(apiError.details);
        } else {
          toast.error(t('ERRORS.DELETE_FAILED'));
          setDeleteOpen(false);
        }
      },
    });
  };

  return (
    <>
      <Surface variant="panel">
        <Surface.Header>
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-3">
              <Button
                variant="ghost"
                size="sm"
                onPress={onBack}
                aria-label={t('common:ACTIONS.BACK')}
              >
                ←
              </Button>
              <div>
                <h1 className="text-xl font-semibold text-[var(--color-text)]">
                  {current.displayName || current.name}
                </h1>
                <p className="text-sm text-[var(--color-text-secondary)]">
                  {t(`TYPES.${typeKey}`)} · {t(`AUTH_METHODS.${authKey}`)}
                </p>
              </div>
            </div>
            <div className="flex items-center gap-2">
              {/* Signing in again is always offered: it is how an integration gets the
                  provider's current scopes, or moves to a fresh grant. */}
              {isOAuth && (
                <Button
                  variant={connected ? 'ghost' : 'primary'}
                  size="sm"
                  onPress={handleConnect}
                  isDisabled={startSignIn.isPending}
                >
                  <LogIn className="w-4 h-4 mr-1" />
                  {connected || lost ? t('ACTIONS.RECONNECT') : t('ACTIONS.CONNECT')}
                </Button>
              )}
              <Button
                variant="ghost"
                size="sm"
                onPress={handleTestConnection}
                isDisabled={testConnection.isPending}
              >
                <Plug className="w-4 h-4 mr-1" />
                {t('ACTIONS.TEST_CONNECTION')}
              </Button>
              <Button variant="ghost" size="sm" onPress={() => setEditOpen(true)}>
                <Pencil className="w-4 h-4 mr-1" />
                {t('common:ACTIONS.EDIT')}
              </Button>
              <Button variant="ghost" size="sm" onPress={() => setRotateOpen(true)}>
                <RotateCw className="w-4 h-4 mr-1" />
                {t('ACTIONS.ROTATE')}
              </Button>
              <Button variant="danger" size="sm" onPress={() => setDeleteOpen(true)}>
                <Trash2 className="w-4 h-4 mr-1" />
                {t('ACTIONS.DELETE')}
              </Button>
            </div>
          </div>
        </Surface.Header>
        <Surface.Body className="p-0">
          {testResult && (
            <div className="p-4">
              <ConnectionTestResultPanel result={testResult} />
            </div>
          )}
          <Tabs>
            <TabList className="px-4">
              <Tab id="overview">{t('DETAIL.TABS.OVERVIEW')}</Tab>
              <Tab id="audit">{t('DETAIL.TABS.AUDIT')}</Tab>
            </TabList>

            <TabPanel id="overview">
              <div className="grid grid-cols-2 gap-6 p-4">
                <div className="space-y-4">
                  <DetailField label={t('COLUMNS.STATUS')}>
                    <div className="flex items-center gap-2">
                      <Badge
                        variant={
                          current.status === 'active'
                            ? 'success'
                            : current.status === 'failed'
                              ? 'danger'
                              : 'default'
                        }
                      >
                        {t(`STATUS.${statusKey}`)}
                      </Badge>
                      <RotationBadge integration={current} />
                    </div>
                  </DetailField>
                  {isOAuth && (
                    <DetailField label={t('DETAIL.AUTHORIZATION')}>
                      <Badge variant={connected ? 'success' : lost ? 'danger' : 'default'}>
                        {connected
                          ? current.oauthState?.account?.login
                            ? t('DETAIL.CONNECTED_AS', { login: current.oauthState.account.login })
                            : t('DETAIL.CONNECTED')
                          : lost
                            ? t('DETAIL.AUTHORIZATION_LOST')
                            : t('DETAIL.NOT_CONNECTED')}
                      </Badge>
                    </DetailField>
                  )}
                  <DetailField label={t('COLUMNS.HEALTH')}>
                    <Badge variant={getHealthVariant(current.health.status)}>
                      {t(`common:HEALTH.BAND.${healthKey}`)}
                    </Badge>
                  </DetailField>
                  {current.provider && (
                    <DetailField label={t('COLUMNS.PROVIDER')}>
                      <span className="text-sm text-[var(--color-text)]">{current.provider}</span>
                    </DetailField>
                  )}
                  {current.tags.length > 0 && (
                    <DetailField label={t('FORM.TAGS')}>
                      <div className="flex flex-wrap gap-1">
                        {current.tags.map((tag) => (
                          <Badge key={tag} variant="default">
                            {tag}
                          </Badge>
                        ))}
                      </div>
                    </DetailField>
                  )}
                </div>
                <div className="space-y-4">
                  <DetailField label={t('DETAIL.CREDENTIALS')}>
                    <div className="space-y-1">
                      {current.credentials && Object.entries(current.credentials).length > 0 ? (
                        Object.entries(current.credentials).map(([key, value]) => (
                          <div key={key} className="flex items-center gap-2">
                            <span className="text-xs font-mono text-[var(--color-text-secondary)]">
                              {key}:
                            </span>
                            <span className="text-xs font-mono text-[var(--color-text)]">
                              {value}
                            </span>
                          </div>
                        ))
                      ) : (
                        <span className="text-sm text-[var(--color-text-secondary)] italic">
                          {t('DETAIL.NO_CREDENTIALS')}
                        </span>
                      )}
                    </div>
                  </DetailField>
                </div>
              </div>
            </TabPanel>

            <TabPanel id="audit">
              <div className="px-4">
                <IntegrationAuditTrail integrationId={integration.integrationId} />
              </div>
            </TabPanel>
          </Tabs>
        </Surface.Body>
      </Surface>

      {/* Keyed so each dialog remounts when it opens or the record changes: both
          seed their form state from `current` in useState initialisers, which only
          run on mount. Without this a reopened dialog would show — and could
          re-submit — pre-edit values. */}
      <RotateCredentialsDialog
        key={`rotate-${current.integrationId}-${current.version}-${rotateOpen}`}
        isOpen={rotateOpen}
        onClose={() => setRotateOpen(false)}
        integration={current}
      />
      <EditIntegrationDialog
        key={`edit-${current.integrationId}-${current.version}-${editOpen}`}
        isOpen={editOpen}
        onClose={() => setEditOpen(false)}
        integration={current}
      />

      <Dialog
        isOpen={deleteOpen}
        onClose={() => {
          setDeleteOpen(false);
          setInUseDetails(null);
        }}
        size="sm"
        aria-label={t('DIALOGS.DELETE_TITLE')}
      >
        {inUseDetails ? (
          <div className="space-y-4">
            <h2 className="text-lg font-semibold text-danger">
              {t('DIALOGS.DELETE_IN_USE_TITLE')}
            </h2>
            <p className="text-sm text-[var(--color-text-secondary)]">
              {t('DIALOGS.DELETE_IN_USE_DESC')}
            </p>
            <div className="space-y-2">
              {inUseDetails.map((item) => (
                <div
                  key={item.id}
                  className="flex items-center gap-2 p-2 rounded-lg bg-[var(--surface-bg)]"
                >
                  <span className="text-sm text-[var(--color-text)]">{item.name || item.id}</span>
                </div>
              ))}
            </div>
            <div className="flex justify-end">
              <Button
                variant="ghost"
                onPress={() => {
                  setDeleteOpen(false);
                  setInUseDetails(null);
                }}
              >
                {t('common:ACTIONS.CLOSE')}
              </Button>
            </div>
          </div>
        ) : (
          <div className="space-y-4">
            <h2 className="text-lg font-semibold text-[var(--color-text)]">
              {t('DIALOGS.DELETE_TITLE')}
            </h2>
            <p className="text-sm text-[var(--color-text-secondary)]">
              {t('DIALOGS.DELETE_CONFIRM')}
            </p>
            <div className="flex justify-end gap-2">
              <Button variant="ghost" onPress={() => setDeleteOpen(false)}>
                {t('common:ACTIONS.CANCEL')}
              </Button>
              <Button
                variant="danger"
                onPress={handleDelete}
                isPending={deleteIntegration.isPending}
              >
                {t('ACTIONS.DELETE')}
              </Button>
            </div>
          </div>
        )}
      </Dialog>
    </>
  );
}

function DetailField({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div>
      <p className="text-xs font-medium text-[var(--color-text-secondary)] mb-1">{label}</p>
      {children}
    </div>
  );
}
