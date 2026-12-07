/**
 * The panel's Origin tab: three layouts by origin kind (person,
 * pipeline run and step, agent session), then source artifacts and the current
 * metadata authorship per namespace.
 *
 * Run, prompt and model links appear only when the caller may open them; otherwise the
 * name and version show as text.
 */

import { useMemo } from 'react';
import { Link } from '@tanstack/react-router';
import { useI18n } from '@/i18n';
import { usePermission } from '@/authorization';
import { Spinner } from '@/shared/components/ui/primitives';
import { formatDateTime, formatRelativeTime } from '@/shared/utils';
import {
  modelLabels,
  promptContributions,
  snapshotLabel,
  type ArtifactRef,
  type Provenance,
} from '@/shared/provenance/types';
import { useEntityActivity, type ActivityItem } from '../../api/lifecycle';
import { usePersonName } from '../../api/people';
import { latestAuthorshipByNamespace } from '../../model/activityModel';
import type { Entity } from '../../types';
import { EntityProvenance } from '../EntityProvenance';
import { useNamespaceLabel } from './useNamespaceLabel';

const METADATA_KINDS = ['metadata.written', 'metadata.promoted', 'metadata.rolled_back'];

function Row({
  label,
  children,
  testId,
}: {
  label: string;
  children: React.ReactNode;
  testId?: string;
}) {
  return (
    <>
      <dt className="text-text-tertiary">{label}</dt>
      <dd className="min-w-0 break-words" data-testid={testId}>
        {children}
      </dd>
    </>
  );
}

function When({ iso }: { iso: string | undefined }) {
  if (!iso) return null;
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return null;
  return (
    <time
      dateTime={iso}
      title={`${date.toISOString()} UTC`}
      tabIndex={0}
      className="outline-none focus-visible:ring-2 focus-visible:ring-primary"
    >
      {formatRelativeTime(iso)}
    </time>
  );
}

function PersonOrigin({ entity, stamp }: { entity: Entity; stamp: Provenance | null }) {
  const { t } = useI18n('entities');
  const resolve = usePersonName();
  const id = stamp?.actor?.id || entity.createdBy;
  const resolved = id ? resolve(id) : undefined;
  const name = !id
    ? t('ACTIVITY.ACTOR_PERSON')
    : resolved === ''
      ? t('ACTIVITY.ACTOR_FORMER_USER')
      : (resolved ?? t('ACTIVITY.ACTOR_PERSON'));
  const at = stamp?.writtenAt || entity.createdAt;
  return (
    <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1" data-testid="origin-layout-person">
      <Row label={t('ACTIVITY.ORIGIN_CREATED_BY')} testId="origin-person-name">
        {name}
      </Row>
      <Row label={t('ACTIVITY.ORIGIN_CREATED')}>
        <When iso={at} />
      </Row>
    </dl>
  );
}

function PipelineOrigin({ stamp }: { stamp: Provenance }) {
  const { t } = useI18n('entities');
  const { can } = usePermission();
  const run = stamp.writerRun;
  if (!run) return null;
  const canOpenRun = can('read', 'PipelineExecution');
  const node = run.node ? snapshotLabel(run.node) : '';
  const nodeVersion = run.node?.version ?? undefined;
  return (
    <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1" data-testid="origin-layout-pipeline">
      <Row label={t('ACTIVITY.ORIGIN_PIPELINE')}>
        {snapshotLabel(run.pipeline)}
        {run.pipeline.version !== undefined ? ` v${run.pipeline.version}` : ''}
      </Row>
      {node ? (
        <Row label={t('ACTIVITY.ORIGIN_STEP')}>
          <code>{node}</code>
          {nodeVersion !== undefined ? ` v${nodeVersion}` : ''}
        </Row>
      ) : null}
      {run.executionId ? (
        <Row label={t('ACTIVITY.ORIGIN_RUN')} testId="origin-run">
          {canOpenRun ? (
            <Link
              to="/workflows/executions"
              search={{ executionId: run.executionId }}
              className="underline"
              data-testid="origin-run-link"
            >
              <code>{run.executionId}</code>
            </Link>
          ) : (
            <code>{run.executionId}</code>
          )}
        </Row>
      ) : null}
      <Row label={t('ACTIVITY.ORIGIN_CREATED')}>
        <When iso={stamp.writtenAt} />
      </Row>
    </dl>
  );
}

function AgentOrigin({ stamp }: { stamp: Provenance }) {
  const { t } = useI18n('entities');
  const agentRun = stamp.agentRun;
  if (!agentRun) return null;
  return (
    <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1" data-testid="origin-layout-agent">
      <Row label={t('ACTIVITY.ORIGIN_AGENT')}>{snapshotLabel(agentRun.agent)}</Row>
      {agentRun.sessionId ? (
        <Row label={t('ACTIVITY.ORIGIN_SESSION')} testId="origin-session">
          <code>{agentRun.sessionId}</code>
        </Row>
      ) : null}
      {agentRun.principal ? (
        <Row label={t('ACTIVITY.ORIGIN_ON_BEHALF_OF')}>{agentRun.principal.id}</Row>
      ) : null}
      <Row label={t('ACTIVITY.ORIGIN_CREATED')}>
        <When iso={stamp.writtenAt} />
      </Row>
    </dl>
  );
}

/** Prompt and model names. Linked (the existing provenance pills) only for callers who may open them. */
function GenerationLinks({ stamp }: { stamp: Provenance }) {
  const { t } = useI18n('entities');
  const { can } = usePermission();
  const prompts = promptContributions(stamp);
  const models = modelLabels(stamp);
  if (prompts.length === 0 && models.length === 0) return null;
  if (can('read', 'Prompt')) return <EntityProvenance provenance={stamp} />;
  const promptNames = [
    ...new Set(
      prompts.map(
        (c) =>
          `${snapshotLabel(c.prompt)}${c.prompt?.version !== undefined ? ` v${c.prompt.version}` : ''}`
      )
    ),
  ];
  return (
    <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1" data-testid="origin-generation-text">
      {promptNames.length ? (
        <Row label={t('ACTIVITY.ORIGIN_PROMPTS')}>{promptNames.join(', ')}</Row>
      ) : null}
      {models.length ? <Row label={t('ACTIVITY.ORIGIN_MODELS')}>{models.join(', ')}</Row> : null}
    </dl>
  );
}

function artifactLabel(ref: ArtifactRef): string {
  const version = ref.version !== undefined ? ` v${ref.version}` : '';
  const ns = ref.namespace ? ` · ${ref.namespace}` : '';
  return `${ref.kind} ${ref.id}${version}${ns}`;
}

function SourceArtifacts({ stamp }: { stamp: Provenance }) {
  const { t } = useI18n('entities');
  const refs = stamp.derivedFrom ?? [];
  return (
    <section aria-labelledby="origin-sources-h" data-testid="origin-sources">
      <h3 id="origin-sources-h" className="mb-1 text-xs font-semibold uppercase text-text-tertiary">
        {t('ACTIVITY.ORIGIN_SOURCES')}
      </h3>
      {refs.length === 0 ? (
        <p className="text-text-secondary">{t('ACTIVITY.ORIGIN_SOURCES_NONE')}</p>
      ) : (
        <ul className="space-y-0.5">
          {refs.map((ref) => (
            <li key={`${ref.kind}:${ref.id}:${ref.version ?? ''}:${ref.namespace ?? ''}`}>
              <code className="break-all">{artifactLabel(ref)}</code>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function MetadataAuthorship({ entityId }: { entityId: string }) {
  const { t } = useI18n('entities');
  const labelNamespace = useNamespaceLabel();
  const { can } = usePermission();
  const allowed = can('read', 'EntityActivity');
  const filters = useMemo(() => ({ kind: METADATA_KINDS }), []);
  const query = useEntityActivity(entityId, filters, { enabled: allowed });
  const resolve = usePersonName();
  if (!allowed) return null;
  const rows: ActivityItem[] = (query.data?.pages ?? []).flatMap((p) => p.items);
  const latest = latestAuthorshipByNamespace(rows);
  return (
    <section aria-labelledby="origin-metadata-h" data-testid="origin-metadata">
      <h3
        id="origin-metadata-h"
        className="mb-1 text-xs font-semibold uppercase text-text-tertiary"
      >
        {t('ACTIVITY.ORIGIN_METADATA')}
      </h3>
      {query.isPending ? (
        <Spinner size="sm" />
      ) : query.isError ? (
        <p className="text-text-secondary" role="alert">
          {t('ACTIVITY.ORIGIN_METADATA_ERROR')}
        </p>
      ) : latest.length === 0 ? (
        <p className="text-text-secondary">{t('ACTIVITY.ORIGIN_METADATA_NONE')}</p>
      ) : (
        <ul className="space-y-0.5">
          {latest.map((row) => {
            const writer = row.provenance?.writerRun
              ? t('ACTIVITY.ACTOR_PIPELINE', {
                  name:
                    row.provenance.writerRun.pipeline?.nameAtWrite ||
                    row.provenance.writerRun.pipeline?.id ||
                    '',
                })
              : row.provenance?.agentRun
                ? t('ACTIVITY.ACTOR_AGENT', {
                    name:
                      row.provenance.agentRun.agent?.nameAtWrite ||
                      row.provenance.agentRun.agent?.id ||
                      '',
                  })
                : row.actor.type === 'user' || row.actor.type === 'api_key'
                  ? resolve(row.actor.id) === ''
                    ? t('ACTIVITY.ACTOR_FORMER_USER')
                    : resolve(row.actor.id) || t('ACTIVITY.ACTOR_PERSON')
                  : t('ACTIVITY.ACTOR_SYSTEM');
            return (
              <li key={row.namespace} data-testid="origin-metadata-row">
                <span className="font-medium">{labelNamespace(row.namespace ?? '')}</span>
                {row.toVersion !== undefined ? ` v${row.toVersion}` : ''} · {writer} ·{' '}
                <time dateTime={row.occurredAt} title={formatDateTime(row.occurredAt)}>
                  {formatRelativeTime(row.occurredAt)}
                </time>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

export function OriginTab({ entity, entityId }: { entity?: Entity; entityId: string }) {
  const { t } = useI18n('entities');
  if (!entity) return <Spinner size="sm" />;
  const stamp = entity.provenance ?? null;
  return (
    <div
      className="space-y-4 text-sm"
      data-testid={stamp ? `origin-${stamp.origin}` : 'origin-none'}
    >
      {!stamp ? (
        <p className="text-text-secondary" data-testid="origin-empty">
          {t('ACTIVITY.ORIGIN_EMPTY')}
        </p>
      ) : stamp.writerRun ? (
        <PipelineOrigin stamp={stamp} />
      ) : stamp.agentRun ? (
        <AgentOrigin stamp={stamp} />
      ) : (
        <PersonOrigin entity={entity} stamp={stamp} />
      )}
      {stamp ? <GenerationLinks stamp={stamp} /> : null}
      {stamp ? <SourceArtifacts stamp={stamp} /> : null}
      {stamp ? <MetadataAuthorship entityId={entityId} /> : null}
    </div>
  );
}
