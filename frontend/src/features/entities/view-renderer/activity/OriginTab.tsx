/**
 * The panel's Provenance tab: how the entity was made (three layouts by origin kind:
 * person, pipeline run and step, agent session), the prompts and models behind it,
 * its source artifacts, and who last wrote each metadata namespace.
 *
 * ## This tab is where provenance lives
 *
 * The page itself no longer states any of it. The header used to carry "Created by
 * <pipeline>" and a wrapped line of prompt pills, and every metadata card ended in a
 * writer · model · date line and a prompt line. In a 300px rail those were cut to
 * "Live-Hour-Interview…" and "Claude Son…", so the page paid the room and the reader
 * still could not read them. They are stated here once, at body size, and the header's
 * "Provenance & activity" control opens it on every entity page.
 *
 * ## Reading rules
 *
 * - Body text is 14px and never below 12px. The earlier tab mixed 10px and 11.5px
 *   captions into 14px rows.
 * - Each block has a heading and a rule above it, so the eye finds "Prompts" or
 *   "Metadata" without reading down a run of same-weight lines.
 * - Labels sit in one fixed column, so values line up.
 *
 * Run, prompt and model links appear only when the caller may open them; otherwise the
 * name and version show as text.
 */

import { useId, useMemo } from 'react';
import { Link } from '@/shared/components/navigation/spaceLinks';
import { useI18n } from '@/i18n';
import { usePermission } from '@/authorization';
import { Spinner } from '@/shared/components/ui/primitives';
import { formatDateTime, formatRelativeTime } from '@/shared/utils';
import { GenerationSource } from '@/features/asset-detail/components/metadata/GenerationSource';
import {
  modelLabels,
  promptContributions,
  snapshotLabel,
  type ArtifactRef,
  type Provenance,
} from '@/shared/provenance/types';
import { useEntityNamespaceVersions, type EntityMetaVersion } from '../../api';
import { useEntityActivity, type ActivityItem } from '../../api/lifecycle';
import { usePersonName } from '../../api/people';
import { latestAuthorshipByNamespace } from '../../model/activityModel';
import type { Entity } from '../../types';
import { displayedVersion } from '../metadata/metadataSectionModel';
import { useNamespaceLabel } from './useNamespaceLabel';

const METADATA_KINDS = ['metadata.written', 'metadata.promoted', 'metadata.rolled_back'];

/** One fixed label column, so every value in a block starts on the same edge. */
const ROWS_CLASS = 'grid grid-cols-[6.5rem_minmax(0,1fr)] gap-x-3 gap-y-2';

/** A headed block. The rule above it is drawn by the tab's `divide-y`. */
function Block({
  title,
  testId,
  children,
}: {
  title: string;
  testId?: string;
  children: React.ReactNode;
}) {
  const headingId = useId();
  return (
    <section aria-labelledby={headingId} data-testid={testId} className="py-4 first:pt-1">
      <h3
        id={headingId}
        className="mb-2.5 text-xs font-semibold uppercase tracking-wide text-text-secondary"
      >
        {title}
      </h3>
      {children}
    </section>
  );
}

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
      <dt className="text-text-secondary">{label}</dt>
      <dd className="min-w-0 break-words text-text" data-testid={testId}>
        {children}
      </dd>
    </>
  );
}

/** A version as a quiet tag beside the name it belongs to. */
function VersionTag({ children }: { children: React.ReactNode }) {
  return (
    <span className="ml-1.5 rounded border border-[var(--surface-border)] px-1.5 py-px text-xs text-text-secondary">
      {children}
    </span>
  );
}

/** "5 hours ago", then the date it stands for, so neither has to be worked out. */
function When({ iso }: { iso: string | undefined }) {
  if (!iso) return null;
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return null;
  return (
    <>
      <time
        dateTime={iso}
        title={`${date.toISOString()} UTC`}
        tabIndex={0}
        className="outline-none focus-visible:ring-2 focus-visible:ring-primary"
      >
        {formatRelativeTime(iso)}
      </time>
      <span className="text-text-secondary" data-testid="origin-when-absolute">
        {' · '}
        {formatDateTime(iso)}
      </span>
    </>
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
    <dl className={ROWS_CLASS} data-testid="origin-layout-person">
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
    <dl className={ROWS_CLASS} data-testid="origin-layout-pipeline">
      <Row label={t('ACTIVITY.ORIGIN_PIPELINE')}>
        <span className="font-medium">{snapshotLabel(run.pipeline)}</span>
        {run.pipeline.version !== undefined ? ` v${run.pipeline.version}` : ''}
      </Row>
      {node ? (
        <Row label={t('ACTIVITY.ORIGIN_STEP')}>
          <code className="text-[13px]">{node}</code>
          {nodeVersion !== undefined ? ` v${nodeVersion}` : ''}
        </Row>
      ) : null}
      {run.executionId ? (
        <Row label={t('ACTIVITY.ORIGIN_RUN')} testId="origin-run">
          {canOpenRun ? (
            <Link
              to="/workflows/executions"
              search={{ executionId: run.executionId }}
              className="text-primary underline-offset-2 hover:underline"
              data-testid="origin-run-link"
            >
              <code className="break-all text-[13px]">{run.executionId}</code>
            </Link>
          ) : (
            <code className="break-all text-[13px]">{run.executionId}</code>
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
    <dl className={ROWS_CLASS} data-testid="origin-layout-agent">
      <Row label={t('ACTIVITY.ORIGIN_AGENT')}>
        <span className="font-medium">{snapshotLabel(agentRun.agent)}</span>
      </Row>
      {agentRun.sessionId ? (
        <Row label={t('ACTIVITY.ORIGIN_SESSION')} testId="origin-session">
          <code className="break-all text-[13px]">{agentRun.sessionId}</code>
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

/** Each distinct prompt as `name vN`, in first-call order. */
function promptNamesOf(stamp: Provenance | null | undefined): string[] {
  return [
    ...new Set(
      promptContributions(stamp).map(
        (c) =>
          `${snapshotLabel(c.prompt)}${c.prompt?.version !== undefined ? ` v${c.prompt.version}` : ''}`
      )
    ),
  ];
}

/**
 * The prompts and models a stamp records. Prompts open the prompt panel for callers
 * who may read them and are plain `name vN` otherwise; models are always text.
 */
function Generation({
  stamp,
  executionId,
  subtitle,
  testId,
}: {
  stamp: Provenance | null | undefined;
  executionId?: string | null;
  subtitle?: string;
  testId: string;
}) {
  const { t } = useI18n('entities');
  const { can } = usePermission();
  const promptNames = promptNamesOf(stamp);
  const models = modelLabels(stamp);
  if (promptNames.length === 0 && models.length === 0) return null;
  const canOpenPrompts = can('read', 'Prompt');
  return (
    <div className="space-y-2" data-testid={canOpenPrompts ? testId : `${testId}-text`}>
      {promptNames.length === 0 ? null : canOpenPrompts ? (
        <GenerationSource
          layout="list"
          provenance={stamp}
          executionId={executionId ?? stamp?.writerRun?.executionId}
          subtitle={subtitle}
          data-testid={`${testId}-prompts`}
        />
      ) : (
        <ul className="space-y-1" data-testid={`${testId}-prompts`}>
          {promptNames.map((name) => (
            <li key={name} className="break-words font-medium">
              {name}
            </li>
          ))}
        </ul>
      )}
      {models.length ? (
        <p className="text-text-secondary" data-testid={`${testId}-models`}>
          {t('ACTIVITY.ORIGIN_MODELS')}: <span className="text-text">{models.join(', ')}</span>
        </p>
      ) : null}
    </div>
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
    <Block title={t('ACTIVITY.ORIGIN_SOURCES')} testId="origin-sources">
      {refs.length === 0 ? (
        <p className="text-text-secondary">{t('ACTIVITY.ORIGIN_SOURCES_NONE')}</p>
      ) : (
        <ul className="space-y-1">
          {refs.map((ref) => (
            <li key={`${ref.kind}:${ref.id}:${ref.version ?? ''}:${ref.namespace ?? ''}`}>
              <code className="break-all text-[13px]">{artifactLabel(ref)}</code>
            </li>
          ))}
        </ul>
      )}
    </Block>
  );
}

/**
 * The ids this entity is known by in other systems (a catalogue number, a knowledge-base
 * id). They say where the record can be traced to, so they sit with its provenance. The
 * generic screen was the only place that showed them.
 */
function ExternalIds({ entity }: { entity: Entity }) {
  const { t } = useI18n('entities');
  const entries = Object.entries(entity.externalIds ?? {}).filter(
    ([key, value]) => key !== '' && value !== undefined && value !== null && String(value) !== ''
  );
  if (entries.length === 0) return null;
  return (
    <Block title={t('DETAIL.EXTERNAL_IDS')} testId="origin-external-ids">
      <dl className={ROWS_CLASS}>
        {entries.map(([key, value]) => (
          <Row key={key} label={key}>
            <code className="break-all text-[13px]">{String(value)}</code>
          </Row>
        ))}
      </dl>
    </Block>
  );
}

/** Who a version says wrote it, when no Activity row is there to say. */
function useVersionWriterLabel(): (version: EntityMetaVersion | null) => string {
  const { t } = useI18n('entities');
  const resolve = usePersonName();
  return (version) => {
    const stamp = version?.provenance;
    if (stamp?.writerRun) {
      return t('ACTIVITY.ACTOR_PIPELINE', { name: snapshotLabel(stamp.writerRun.pipeline) });
    }
    if (stamp?.agentRun) {
      return t('ACTIVITY.ACTOR_AGENT', { name: snapshotLabel(stamp.agentRun.agent) });
    }
    // A run wrote it but the stamp did not name the pipeline, or nobody is recorded.
    if (!version?.createdBy || version.createdByRunId) return t('ACTIVITY.ACTOR_SYSTEM');
    const person = resolve(version.createdBy);
    return person === '' ? t('ACTIVITY.ACTOR_FORMER_USER') : person || t('ACTIVITY.ACTOR_PERSON');
  };
}

/**
 * One namespace: its name and version, who wrote it and when, then the prompts and
 * models that version records.
 *
 * The Activity row (when the caller may read Activity) names the writer and the time
 * with no extra read. The version read adds what Activity does not carry: the prompt,
 * the model, the run to open and the confidence. It is the read the metadata card
 * already makes, so a namespace shown on the page costs nothing more here.
 */
function NamespaceRow({
  entityId,
  namespace,
  label,
  showNamespaceId,
  row,
}: {
  entityId: string;
  namespace: string;
  label: string;
  /** Two namespaces share this label, so the id is what tells them apart. */
  showNamespaceId: boolean;
  row: ActivityItem | undefined;
}) {
  const { t } = useI18n('entities');
  const { can } = usePermission();
  const resolve = usePersonName();
  const versionWriter = useVersionWriterLabel();
  const versions = useEntityNamespaceVersions(entityId, namespace);

  const version = useMemo(() => {
    const written = versions.data?.versions?.find((v) => v.version === row?.toVersion);
    return written ?? displayedVersion(versions.data);
  }, [versions.data, row?.toVersion]);

  // Listed from the entity's own metadata map and the version read has nothing to
  // say (still loading, failed, or not a versioned namespace): no row to draw.
  if (!row && !version) return null;

  const activityWriter = !row
    ? null
    : row.provenance?.writerRun
      ? t('ACTIVITY.ACTOR_PIPELINE', {
          name:
            row.provenance.writerRun.pipeline?.nameAtWrite ||
            row.provenance.writerRun.pipeline?.id ||
            '',
        })
      : row.provenance?.agentRun
        ? t('ACTIVITY.ACTOR_AGENT', {
            name:
              row.provenance.agentRun.agent?.nameAtWrite || row.provenance.agentRun.agent?.id || '',
          })
        : row.actor.type === 'user' || row.actor.type === 'api_key'
          ? resolve(row.actor.id) === ''
            ? t('ACTIVITY.ACTOR_FORMER_USER')
            : resolve(row.actor.id) || t('ACTIVITY.ACTOR_PERSON')
          : t('ACTIVITY.ACTOR_SYSTEM');
  const writer = activityWriter ?? versionWriter(version);
  const versionNumber = row?.toVersion ?? version?.version;
  const at = row?.occurredAt ?? version?.createdAt;
  const executionId =
    version?.provenance?.writerRun?.executionId || row?.provenance?.writerRun?.executionId;
  const confidence =
    typeof version?.confidence === 'number' && Number.isFinite(version.confidence)
      ? Math.round(version.confidence * 100)
      : null;

  return (
    <li className="space-y-1 py-2.5 first:pt-0 last:pb-0" data-testid="origin-metadata-row">
      <p className="flex flex-wrap items-baseline gap-x-2">
        <span className="min-w-0 break-words">
          <span className="font-medium text-text">{label}</span>
          {versionNumber !== undefined ? <VersionTag>{`v${versionNumber}`}</VersionTag> : null}
        </span>
        {at ? (
          <time
            dateTime={at}
            title={formatDateTime(at)}
            className="ml-auto shrink-0 text-xs text-text-secondary"
          >
            {formatRelativeTime(at)}
          </time>
        ) : null}
      </p>
      {showNamespaceId ? (
        <p className="break-all font-mono text-xs text-text-secondary">{namespace}</p>
      ) : null}
      <p className="break-words text-text-secondary">
        {executionId && can('read', 'PipelineExecution') ? (
          <Link
            to="/workflows/executions"
            search={{ executionId }}
            className="text-primary underline-offset-2 hover:underline"
            data-testid="origin-metadata-run-link"
          >
            {writer}
          </Link>
        ) : (
          writer
        )}
        {confidence !== null ? (
          <span data-testid="origin-metadata-confidence">
            {' · '}
            {t('VIEW_RENDERER.CONFIDENCE', { percent: confidence })}
          </span>
        ) : null}
      </p>
      <Generation
        stamp={version?.provenance}
        executionId={version?.executionId}
        subtitle={label}
        testId="origin-metadata-generation"
      />
    </li>
  );
}

/**
 * Who last wrote each metadata namespace.
 *
 * The namespaces come from two places. Activity names every namespace that was ever
 * written, newest write first, and is read only by a caller who may read it and only
 * for an entity that has a creation stamp (an unstamped entity reads no Activity, as
 * before). The entity's own metadata map names what it holds now, and needs no grant
 * beyond reading the entity, so a reader without Activity still sees who wrote the
 * metadata on the page in front of them.
 */
function MetadataAuthorship({
  entity,
  entityId,
  readActivity,
}: {
  entity: Entity;
  entityId: string;
  readActivity: boolean;
}) {
  const { t } = useI18n('entities');
  const labelNamespace = useNamespaceLabel();
  const filters = useMemo(() => ({ kind: METADATA_KINDS }), []);
  const query = useEntityActivity(entityId, filters, { enabled: readActivity });

  const rows: ActivityItem[] = (query.data?.pages ?? []).flatMap((p) => p.items);
  const latest = latestAuthorshipByNamespace(rows);
  const byNamespace = new Map(latest.map((row) => [row.namespace ?? '', row]));
  const held = Object.keys(entity.metadata ?? {});
  const namespaces = [...new Set([...byNamespace.keys(), ...held])]
    .filter(Boolean)
    .sort((a, b) => a.localeCompare(b));

  const labels = new Map(namespaces.map((ns) => [ns, labelNamespace(ns)]));
  const labelCounts = new Map<string, number>();
  for (const label of labels.values()) labelCounts.set(label, (labelCounts.get(label) ?? 0) + 1);

  return (
    <Block title={t('ACTIVITY.ORIGIN_METADATA')} testId="origin-metadata">
      {readActivity && query.isPending ? (
        <Spinner size="sm" />
      ) : readActivity && query.isError && namespaces.length === 0 ? (
        <p className="text-text-secondary" role="alert">
          {t('ACTIVITY.ORIGIN_METADATA_ERROR')}
        </p>
      ) : namespaces.length === 0 ? (
        <p className="text-text-secondary">{t('ACTIVITY.ORIGIN_METADATA_NONE')}</p>
      ) : (
        <ul className="divide-y divide-[var(--surface-border)]">
          {namespaces.map((namespace) => {
            const label = labels.get(namespace) ?? namespace;
            return (
              <NamespaceRow
                key={namespace}
                entityId={entityId}
                namespace={namespace}
                label={label}
                showNamespaceId={(labelCounts.get(label) ?? 0) > 1}
                row={byNamespace.get(namespace)}
              />
            );
          })}
        </ul>
      )}
    </Block>
  );
}

export function OriginTab({ entity, entityId }: { entity?: Entity; entityId: string }) {
  const { t } = useI18n('entities');
  const { can } = usePermission();
  if (!entity) return <Spinner size="sm" />;
  const stamp = entity.provenance ?? null;
  const hasGeneration =
    stamp !== null && (promptContributions(stamp).length > 0 || modelLabels(stamp).length > 0);
  const readActivity = stamp !== null && can('read', 'EntityActivity');
  const holdsMetadata = Object.keys(entity.metadata ?? {}).length > 0;
  return (
    <div
      className="divide-y divide-[var(--panel-border)] text-sm leading-5 text-text"
      data-testid={stamp ? `origin-${stamp.origin}` : 'origin-none'}
    >
      <Block title={t('ACTIVITY.ORIGIN_HEADING')} testId="origin-creation">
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
      </Block>
      {hasGeneration ? (
        <Block title={t('ACTIVITY.ORIGIN_PROMPTS_AND_MODELS')} testId="origin-generation-block">
          <Generation stamp={stamp} testId="origin-generation" />
        </Block>
      ) : null}
      {stamp ? <SourceArtifacts stamp={stamp} /> : null}
      <ExternalIds entity={entity} />
      {/*
        Mounted only when it has something to read or to list. An entity with no
        stamp and no metadata, or one read by a caller without Activity, must cost
        no request here, and an empty "Metadata" block would say nothing.
      */}
      {readActivity || holdsMetadata ? (
        <MetadataAuthorship entity={entity} entityId={entityId} readActivity={readActivity} />
      ) : null}
    </div>
  );
}
