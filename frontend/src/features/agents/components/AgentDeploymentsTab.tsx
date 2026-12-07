/**
 * Deployments tab (operators).
 *
 * Lists the agent's deployments with their version, runtime profile, inbound,
 * weight, tenant routing, health and status. Operators add one from a runtime
 * profile the platform owns (`POST /agents/{agentId}/deployments`) and change its
 * weight, tenant routing or status (`PATCH`). Retiring asks first. Everyone else
 * never sees this tab: the API answers operators only.
 */

import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { Button, Dialog, Input, Select, SelectItem } from '@/config/design-system';
import { Spinner } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';

import {
  agentKeys,
  createDeployment,
  listAgentDeployments,
  listRuntimeProfiles,
  updateDeployment,
} from '../api/agentsApi';
import type { AgentDeployment, AgentVersion, DeploymentHealth } from '../types';
import { parseTenants, parseWeight } from '../utils/deploymentFields';

const errorText = (error: unknown, fallback: string) =>
  error instanceof Error && error.message ? error.message : fallback;

const HEALTH_CLASS: Record<DeploymentHealth, string> = {
  healthy: 'text-success',
  degraded: 'text-warning',
  unhealthy: 'text-danger',
  unknown: 'text-text-tertiary',
};

export function AgentDeploymentsTab({
  agentId,
  versions,
}: {
  agentId: string;
  versions: AgentVersion[];
}) {
  const { t } = useI18n('agents');
  const [editing, setEditing] = useState<AgentDeployment | 'new' | null>(null);
  const deployments = useQuery({
    queryKey: [...agentKeys.detail(agentId), 'deployments'],
    queryFn: () => listAgentDeployments(agentId),
  });

  if (versions.length === 0) {
    return <p className="text-sm text-text-secondary">{t('DEPLOYMENTS.NO_VERSION')}</p>;
  }
  if (deployments.isLoading) return <Spinner size="md" />;
  if (deployments.isError) {
    return (
      <div role="alert" className="flex items-center gap-3 text-sm text-danger">
        {errorText(deployments.error, t('DEPLOYMENTS.LOAD_FAILED'))}
        <Button size="sm" variant="secondary" onPress={() => void deployments.refetch()}>
          {t('DEPLOYMENTS.RETRY')}
        </Button>
      </div>
    );
  }

  const rows = deployments.data ?? [];
  return (
    <div className="flex flex-col gap-3">
      <div className="flex justify-end">
        <Button variant="secondary" onPress={() => setEditing('new')}>
          {t('DEPLOYMENTS.ADD')}
        </Button>
      </div>
      <table className="w-full text-sm" aria-label={t('DEPLOYMENTS.TITLE')}>
        <thead>
          <tr className="text-left text-text-tertiary">
            <th className="py-1">{t('DEPLOYMENTS.VERSION')}</th>
            <th>{t('DEPLOYMENTS.PROFILE')}</th>
            <th>{t('DEPLOYMENTS.INBOUND')}</th>
            <th>{t('DEPLOYMENTS.WEIGHT')}</th>
            <th>{t('DEPLOYMENTS.ROUTING')}</th>
            <th>{t('DEPLOYMENTS.HEALTH')}</th>
            <th>{t('DEPLOYMENTS.STATUS')}</th>
            <th>
              <span className="sr-only">{t('DEPLOYMENTS.ACTIONS')}</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {rows.map((d) => (
            <tr key={d.id} className="border-t border-border">
              <td className="py-1 font-mono">{d.version}</td>
              <td>
                {d.runtimeProfileId} · {d.framework}
              </td>
              <td>
                {d.inbound === 'jwt'
                  ? t('DEPLOYMENTS.INBOUND_CHAT')
                  : t('DEPLOYMENTS.INBOUND_TASK')}
              </td>
              <td>{d.weight}</td>
              <td>
                {d.tenantRouting.length ? d.tenantRouting.join(', ') : t('DEPLOYMENTS.ALL_TENANTS')}
              </td>
              <td className={HEALTH_CLASS[d.health]}>
                {t(`DEPLOYMENTS.HEALTH_${d.health.toUpperCase()}`)}
              </td>
              <td>{t(`DEPLOYMENTS.STATUS_${d.status.toUpperCase()}`)}</td>
              <td className="text-right">
                {d.status !== 'retired' && (
                  <Button size="sm" variant="secondary" onPress={() => setEditing(d)}>
                    {t('DEPLOYMENTS.EDIT')}
                  </Button>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {editing && (
        <DeploymentDialog
          agentId={agentId}
          versions={versions}
          deployment={editing === 'new' ? null : editing}
          onClose={() => setEditing(null)}
        />
      )}
    </div>
  );
}

function DeploymentDialog({
  agentId,
  versions,
  deployment,
  onClose,
}: {
  agentId: string;
  versions: AgentVersion[];
  deployment: AgentDeployment | null;
  onClose: () => void;
}) {
  const { t } = useI18n('agents');
  const queryClient = useQueryClient();
  const adding = deployment === null;
  const [version, setVersion] = useState(versions[0]?.version ?? '');
  const [profileId, setProfileId] = useState('');
  const [weight, setWeight] = useState(String(deployment?.weight ?? 100));
  const [tenants, setTenants] = useState((deployment?.tenantRouting ?? []).join(', '));
  const [confirmRetire, setConfirmRetire] = useState(false);

  const profiles = useQuery({
    queryKey: [...agentKeys.all, 'runtime-profiles'],
    queryFn: listRuntimeProfiles,
    enabled: adding,
    staleTime: 60000,
  });
  const done = () => {
    void queryClient.invalidateQueries({ queryKey: [...agentKeys.detail(agentId), 'deployments'] });
    onClose();
  };
  const save = useMutation({
    mutationFn: async (retire: boolean) => {
      const w = parseWeight(weight) ?? 0;
      if (adding) {
        return createDeployment(agentId, {
          version,
          runtimeProfileId: profileId,
          weight: w,
          tenantRouting: parseTenants(tenants),
        });
      }
      return updateDeployment(
        agentId,
        deployment.id,
        retire ? { status: 'retired' } : { weight: w, tenantRouting: parseTenants(tenants) }
      );
    },
    onSuccess: done,
  });
  const weightValid = parseWeight(weight) !== null;
  const canSave = weightValid && (!adding || (version && profileId)) && !save.isPending;

  return (
    <Dialog
      isOpen
      onClose={onClose}
      aria-label={adding ? t('DEPLOYMENTS.ADD') : t('DEPLOYMENTS.EDIT')}
    >
      <h2 className="text-lg font-semibold text-text">
        {adding ? t('DEPLOYMENTS.ADD') : t('DEPLOYMENTS.EDIT')}
      </h2>
      <div className="flex flex-col gap-3 mt-3">
        {adding && (
          <>
            <Select<{ id: string; label: string }>
              label={t('DEPLOYMENTS.VERSION')}
              items={versions.map((v) => ({ id: v.version, label: v.version }))}
              selectedKey={version || null}
              onSelectionChange={(k) => setVersion(String(k ?? ''))}
            >
              {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
            </Select>
            {profiles.isLoading ? (
              <Spinner size="sm" />
            ) : profiles.isError ? (
              <div role="alert" className="text-sm text-danger flex items-center gap-2">
                {t('DEPLOYMENTS.PROFILES_FAILED')}
                <Button size="sm" variant="secondary" onPress={() => void profiles.refetch()}>
                  {t('DEPLOYMENTS.RETRY')}
                </Button>
              </div>
            ) : (
              <Select<{ id: string; label: string }>
                label={t('DEPLOYMENTS.PROFILE')}
                items={(profiles.data ?? []).map((p) => ({
                  id: p.id,
                  label: `${p.id} · ${p.framework} · ${p.inbound}${p.ready ? '' : ` (${t('DEPLOYMENTS.NOT_READY')})`}`,
                }))}
                selectedKey={profileId || null}
                onSelectionChange={(k) => setProfileId(String(k ?? ''))}
              >
                {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
              </Select>
            )}
          </>
        )}
        <div>
          <Input
            label={t('DEPLOYMENTS.WEIGHT')}
            value={weight}
            onChange={setWeight}
            isInvalid={!weightValid}
            inputMode="numeric"
          />
          <p
            className={`mt-1 text-xs ${weightValid ? 'text-text-tertiary' : 'text-danger'}`}
            role={weightValid ? undefined : 'alert'}
          >
            {weightValid ? t('DEPLOYMENTS.WEIGHT_HELP') : t('DEPLOYMENTS.WEIGHT_INVALID')}
          </p>
        </div>
        <div>
          <Input label={t('DEPLOYMENTS.ROUTING')} value={tenants} onChange={setTenants} />
          <p className="mt-1 text-xs text-text-tertiary">{t('DEPLOYMENTS.ROUTING_HELP')}</p>
        </div>
      </div>
      {save.isError && (
        <p className="text-sm text-danger mt-3" role="alert">
          {errorText(save.error, t('DEPLOYMENTS.SAVE_FAILED'))}
        </p>
      )}
      {confirmRetire ? (
        <div className="mt-4 flex items-center justify-end gap-2" role="alertdialog">
          <span className="text-sm text-text">{t('DEPLOYMENTS.RETIRE_CONFIRM')}</span>
          <Button variant="secondary" onPress={() => setConfirmRetire(false)}>
            {t('DETAIL.CANCEL')}
          </Button>
          <Button variant="primary" onPress={() => save.mutate(true)}>
            {t('DEPLOYMENTS.RETIRE')}
          </Button>
        </div>
      ) : (
        <div className="flex gap-2 justify-end mt-6">
          {!adding && (
            <Button variant="secondary" onPress={() => setConfirmRetire(true)}>
              {t('DEPLOYMENTS.RETIRE')}
            </Button>
          )}
          <Button variant="secondary" onPress={onClose}>
            {t('DETAIL.CANCEL')}
          </Button>
          <Button variant="primary" isDisabled={!canSave} onPress={() => save.mutate(false)}>
            {save.isPending ? t('DETAIL.SAVING') : t('DETAIL.SAVE')}
          </Button>
        </div>
      )}
    </Dialog>
  );
}
