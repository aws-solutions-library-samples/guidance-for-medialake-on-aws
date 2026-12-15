/**
 * PipelineStateBrowser — read-only view of a pipeline's state store.
 *
 * Scope picker, the scope's groups (paged), the documents of one group, and the
 * selected document's value with its revision, writer (linking to the run that
 * wrote it), size and expiry. A sensitive document shows a lock and why its value
 * is hidden; a value over 1 MiB is not fetched. Everything comes from the two
 * read-only routes in `../api/pipelineState`; nothing here writes.
 */

import { useState } from 'react';
import { Link } from '@tanstack/react-router';
import { ArrowLeft, Database, Lock } from 'lucide-react';
import { useI18n } from '@/i18n';
import { toKeySegment } from '@/i18n/keySegment';
import {
  Badge,
  Button,
  Input,
  Select,
  SelectItem,
  Spinner,
} from '@/shared/components/ui/primitives';
import { formatDateTime } from '@/shared/utils/format';
import { JsonView } from '@/shared/components/structured';
import {
  usePipelineStateDocument,
  usePipelineStateList,
  type PipelineStateDocumentSummary,
  type PipelineStateGroupSummary,
  type PipelineStateNamespace,
  type PipelineStateScope,
} from '../api/pipelineState';
import { stateBytes } from '../model/pipelineStateSettings';

const SCOPES: PipelineStateScope[] = ['pipeline', 'step', 'execution', 'trigger'];
const NAMESPACES: PipelineStateNamespace[] = ['deployed', 'test'];
const PAGE_SIZE = 25;

export interface PipelineStateSelection {
  scope?: PipelineStateScope;
  group?: string;
  instanceId?: string;
  executionId?: string;
  name?: string;
}

export interface PipelineStateBrowserProps {
  pipelineId: string;
  /** Opens at this document (a step's "Open in State" link). */
  initial?: PipelineStateSelection;
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error ?? '');
}

export function PipelineStateBrowser({ pipelineId, initial }: PipelineStateBrowserProps) {
  const { t } = useI18n('workflows');
  const [scope, setScope] = useState<PipelineStateScope>(initial?.scope ?? 'pipeline');
  const [ns, setNs] = useState<PipelineStateNamespace>('deployed');
  const [instanceId, setInstanceId] = useState(initial?.instanceId ?? '');
  const [executionId, setExecutionId] = useState(initial?.executionId ?? '');
  // The picked group: its raw value (display, deep links) and, once picked from
  // the listing, its encoded key, which is what reaches an ungrouped pipeline.
  const [group, setGroup] = useState<string | undefined>(initial?.group);
  const [gk, setGk] = useState<string | undefined>(undefined);
  const [name, setName] = useState<string | undefined>(initial?.name);
  const [cursor, setCursor] = useState<string | null>(null);
  const [cursors, setCursors] = useState<(string | null)[]>([]);

  // Groups list for the pipeline and step scopes until one is picked; the other
  // scopes (and a picked group) list documents directly.
  const listsGroups = (scope === 'pipeline' || scope === 'step') && group === undefined;
  const list = usePipelineStateList(pipelineId, {
    scope,
    ns,
    instanceId,
    executionId,
    group: listsGroups ? undefined : group,
    gk: listsGroups ? undefined : gk,
    limit: PAGE_SIZE,
    cursor,
  });
  const document = usePipelineStateDocument(
    pipelineId,
    { scope, ns, instanceId, executionId, group, gk, name },
    { enabled: !!name }
  );

  const reset = () => {
    setGroup(undefined);
    setGk(undefined);
    setName(undefined);
    setCursor(null);
    setCursors([]);
  };

  const pickGroup = (summary: PipelineStateGroupSummary) => {
    setGroup(summary.group);
    setGk(summary.gk);
    setName(undefined);
    setCursor(null);
    setCursors([]);
  };

  const nextPage = (next: string | null) => {
    setCursors((prev) => [...prev, cursor]);
    setCursor(next);
  };

  const scopeItems = SCOPES.map((id) => ({
    id,
    label: t(`STATE.SCOPE_${toKeySegment(id)}`),
  }));
  const nsItems = NAMESPACES.map((id) => ({ id, label: t(`STATE.NS_${toKeySegment(id)}`) }));

  return (
    <div className="flex flex-col gap-3" data-testid="pipeline-state-browser">
      <div className="flex flex-wrap items-end gap-2">
        <Select
          label={t('STATE.SCOPE_PICKER')}
          items={scopeItems}
          selectedKey={scope}
          onSelectionChange={(key) => {
            if (!key) return;
            setScope(key as PipelineStateScope);
            reset();
          }}
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>
        <Select
          label={t('STATE.NAMESPACE')}
          items={nsItems}
          selectedKey={ns}
          onSelectionChange={(key) => {
            if (!key) return;
            setNs(key as PipelineStateNamespace);
            reset();
          }}
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>
        {scope === 'step' && (
          <Input
            label={t('STATE.INSTANCE_ID')}
            value={instanceId}
            onChange={(value) => {
              setInstanceId(value.trim());
              reset();
            }}
            size="sm"
          />
        )}
        {scope === 'execution' && (
          <Input
            label={t('STATE.EXECUTION_ID')}
            value={executionId}
            onChange={(value) => {
              setExecutionId(value.trim());
              reset();
            }}
            size="sm"
          />
        )}
      </div>

      <div className="grid gap-3 md:grid-cols-[minmax(0,1fr)_minmax(0,1.4fr)]">
        <section aria-label={listsGroups ? t('STATE.GROUPS') : t('STATE.DOCUMENTS')}>
          {!listsGroups && (scope === 'pipeline' || scope === 'step') && (
            <Button size="sm" variant="ghost" onPress={reset}>
              <ArrowLeft className="h-3.5 w-3.5" aria-hidden />
              {t('STATE.BACK_TO_GROUPS')}
            </Button>
          )}
          {group !== undefined && <p className="px-1 py-1 font-mono text-xs text-text">{group}</p>}
          <StateListBody
            loading={list.isLoading}
            error={list.error}
            needsAddress={
              (scope === 'step' && !instanceId) || (scope === 'execution' && !executionId)
            }
            enabled={list.data?.stateEnabled !== false}
            groups={listsGroups ? (list.data?.groups ?? []) : undefined}
            items={listsGroups ? undefined : (list.data?.items ?? [])}
            selectedName={name}
            onGroup={pickGroup}
            onDocument={(item) => setName(item.name)}
          />
          <div className="mt-2 flex gap-2">
            {cursors.length > 0 && (
              <Button
                size="sm"
                variant="ghost"
                onPress={() => {
                  const previous = cursors[cursors.length - 1] ?? null;
                  setCursors((prev) => prev.slice(0, -1));
                  setCursor(previous);
                }}
              >
                <ArrowLeft className="h-3.5 w-3.5" aria-hidden />
              </Button>
            )}
            {list.data?.nextCursor && (
              <Button size="sm" variant="ghost" onPress={() => nextPage(list.data!.nextCursor)}>
                {t('STATE.LOAD_MORE')}
              </Button>
            )}
          </div>
        </section>

        <section aria-live="polite">
          {!name ? (
            <p className="text-sm text-text-secondary">{t('STATE.SELECT_DOCUMENT')}</p>
          ) : document.isLoading ? (
            <Spinner size="sm" />
          ) : document.error ? (
            <p className="text-sm text-danger" role="alert">
              {t('STATE.LOAD_ERROR', { message: errorMessage(document.error) })}
            </p>
          ) : document.data ? (
            <StateDocumentView pipelineId={pipelineId} document={document.data} />
          ) : null}
        </section>
      </div>
    </div>
  );
}

interface StateListBodyProps {
  loading: boolean;
  error: unknown;
  needsAddress: boolean;
  enabled: boolean;
  groups?: PipelineStateGroupSummary[];
  items?: PipelineStateDocumentSummary[];
  selectedName?: string;
  onGroup: (group: PipelineStateGroupSummary) => void;
  onDocument: (item: PipelineStateDocumentSummary) => void;
}

function StateListBody({
  loading,
  error,
  needsAddress,
  enabled,
  groups,
  items,
  selectedName,
  onGroup,
  onDocument,
}: StateListBodyProps) {
  const { t } = useI18n('workflows');
  if (needsAddress)
    return <p className="text-sm text-text-secondary">{t('STATE.NEEDS_ADDRESS')}</p>;
  if (loading) return <Spinner size="sm" />;
  if (error) {
    return (
      <p className="text-sm text-danger" role="alert">
        {t('STATE.LOAD_ERROR', { message: errorMessage(error) })}
      </p>
    );
  }
  if (!enabled) return <p className="text-sm text-text-secondary">{t('STATE.NOT_ENABLED')}</p>;
  if (groups) {
    if (groups.length === 0) {
      return <p className="text-sm text-text-secondary">{t('STATE.NO_GROUPS')}</p>;
    }
    return (
      <ul className="flex flex-col gap-1">
        {groups.map((g) => (
          <li key={g.gk}>
            <button
              type="button"
              onClick={() => onGroup(g)}
              className="flex w-full items-center justify-between gap-2 rounded-md px-2 py-1 text-left text-sm hover:bg-[var(--surface-bg-hover)]"
            >
              <span className="truncate font-mono text-xs text-text">{g.group}</span>
              <span className="shrink-0 text-xs text-text-secondary">
                {t('STATE.DOCUMENT_COUNT', { count: g.documents })}
              </span>
            </button>
          </li>
        ))}
      </ul>
    );
  }
  const docs = items ?? [];
  if (docs.length === 0) {
    return <p className="text-sm text-text-secondary">{t('STATE.NO_DOCUMENTS')}</p>;
  }
  return (
    <ul className="flex flex-col gap-1">
      {docs.map((item) => {
        const size = stateBytes(item.sizeBytes);
        return (
          <li key={item.name}>
            <button
              type="button"
              onClick={() => onDocument(item)}
              aria-current={item.name === selectedName ? 'true' : undefined}
              className="flex w-full items-center justify-between gap-2 rounded-md px-2 py-1 text-left text-sm hover:bg-[var(--surface-bg-hover)] aria-[current=true]:bg-[var(--surface-bg-hover)]"
            >
              <span className="flex min-w-0 items-center gap-1">
                {item.sensitive && (
                  <Lock className="h-3 w-3 shrink-0 text-text-secondary" aria-hidden />
                )}
                <span className="truncate font-mono text-xs text-text">{item.name}</span>
              </span>
              <span className="shrink-0 text-xs text-text-secondary">
                {t('STATE.REVISION', { revision: item.revision })}
                {item.sizeBytes !== undefined &&
                  ` · ${t(`STATE.SIZE_${size.unit}`, { amount: size.amount })}`}
              </span>
            </button>
          </li>
        );
      })}
    </ul>
  );
}

function StateDocumentView({
  pipelineId,
  document,
}: {
  pipelineId: string;
  document: NonNullable<ReturnType<typeof usePipelineStateDocument>['data']>;
}) {
  const { t } = useI18n('workflows');
  const size = stateBytes(document.sizeBytes);
  const executionId = document.writer?.executionId;
  return (
    <div className="flex flex-col gap-2" data-testid="pipeline-state-document">
      <div className="flex flex-wrap items-center gap-1.5">
        <Database className="h-3.5 w-3.5 text-text-secondary" aria-hidden />
        <span className="font-mono text-sm text-text">{document.name}</span>
        <Badge variant="default">{t('STATE.REVISION', { revision: document.revision })}</Badge>
        {document.sizeBytes !== undefined && (
          <Badge variant="default">{t(`STATE.SIZE_${size.unit}`, { amount: size.amount })}</Badge>
        )}
        {document.kind === 'counter' && <Badge variant="default">{t('STATE.COUNTER')}</Badge>}
        {document.overflow && <Badge variant="default">{t('STATE.OVERFLOW')}</Badge>}
        {document.sensitive && <Badge variant="warning">{t('STATE.SENSITIVE')}</Badge>}
      </div>
      <div className="flex flex-col gap-0.5 text-xs text-text-secondary">
        {document.writer?.nodeId && (
          <p>
            {t('STATE.WRITER', {
              node: `${document.writer.nodeId}${document.writer.version ? `@${document.writer.version}` : ''}`,
            })}
            {executionId && (
              <>
                {' · '}
                <Link
                  to="/workflows/canvas/$pipelineId"
                  params={{ pipelineId }}
                  search={{ executionId }}
                  className="text-primary hover:underline"
                >
                  {t('STATE.OPEN_EXECUTION')}
                </Link>
              </>
            )}
          </p>
        )}
        {document.updatedAt && (
          <p>{t('STATE.UPDATED', { date: formatDateTime(document.updatedAt) })}</p>
        )}
        {document.expiresAt && (
          <p>{t('STATE.EXPIRES', { date: formatDateTime(document.expiresAt * 1000) })}</p>
        )}
      </div>
      {document.redacted ? (
        <p className="flex items-center gap-1.5 text-sm text-text-secondary">
          <Lock className="h-3.5 w-3.5" aria-hidden />
          {t('STATE.SENSITIVE_HIDDEN')}
        </p>
      ) : document.truncated ? (
        <p className="text-sm text-text-secondary">{t('STATE.TRUNCATED')}</p>
      ) : (
        // The shared tree, opened in full: the same content the printed JSON
        // showed, with branches that can now be shut. Not masked here — a
        // sensitive entry is withheld whole by the server (`redacted`, above),
        // and state names such as `next_token` would trip a name-based mask.
        <div
          className="max-h-96 overflow-auto rounded-md border border-border bg-surface p-2"
          data-testid="state-value"
        >
          <JsonView value={document.value} expandDepth="all" mask={false} />
        </div>
      )}
    </div>
  );
}
