/**
 * StepInspector — everything a pipeline step recorded about itself, in one place.
 *
 * ONE component serves both the execution-detail timeline and the replay canvas
 * node drawer. That is deliberate: two implementations of "show me this step"
 * would inevitably drift, and the drifting half is the one an operator hits at
 * 3am.
 *
 * The tab set is DERIVED FROM THE DATA, not hardcoded. The API returns whatever
 * documents the step actually persisted, so:
 *   - a step with no `input.json` (every node except the entry node) simply has
 *     no Input tab, instead of an Input tab that resolves to nothing;
 *   - a node that starts emitting a new document role grows a tab with no client
 *     change;
 *   - a media artifact renders as media because its content type says so.
 *
 * Logs work for ANY status, not just failures. A succeeded step whose output
 * looks wrong is exactly when logs matter most, and the previous surface hid
 * them behind a failed-only gate.
 *
 * The tab model itself lives in `stepInspectorModel.ts`.
 */

import { useMemo, useState, type ReactNode } from 'react';
import { clsx } from 'clsx';
import { FileText, Files, ArrowUpRight, Info, ScrollText } from 'lucide-react';
import { useI18n } from '@/i18n';
import {
  Badge,
  Segment,
  SegmentedGroup,
  Spinner,
  Tab,
  TabList,
  TabPanel,
  Tabs,
} from '@/shared/components/ui/primitives';
import { usePipelinePermissions } from '@/authorization/hooks/usePipelinePermissions';
import { useStepArtifacts, type StepArtifactsResponse, type StepDocument } from '../api/executions';
import { DocumentRenderer } from './DocumentRenderer';
import { CallsRenderer } from './CallsRenderer';
import { StepLogViewer } from './StepLogViewer';
import { nodeReference, referenceablePaths } from '@/features/workflow-canvas/utils/nodeReference';
import { CopyReferenceButton } from '@/features/workflow-canvas/components/CopyReferenceButton';
import {
  buildTabs,
  documentLabelKey,
  fileName,
  formatBytes,
  isFileId,
  resolveActiveFile,
  resolveActiveTab,
  type InspectorFile,
  type InspectorTab,
} from './stepInspectorModel';
import type { StepExecution } from '../types';

/** Statuses that mean the step is still producing evidence — tail its logs. */
const RUNNING_STATUSES = new Set(['running', 'waiting', 'paused']);

export interface StepInspectorProps {
  pipelineId: string;
  executionId: string;
  /** The step being inspected — supplies its name, attempt and status. */
  step: Pick<StepExecution, 'stepName' | 'attempt' | 'status'>;
  /** Start on a specific tab (deep links). Ignored when the tab is absent. */
  defaultTab?: string;
  /**
   * Called whenever the visible tab changes, so a container can sync the URL.
   * Inside the Files tab it reports the FILE's id (`doc:artifact:<n>`), so a
   * shared link opens the same file, not just the list it sits in.
   */
  onTabChange?: (tabId: string) => void;
  /**
   * Go to another step of this run. When given, the Upstream tab's step names
   * are links; without it they are plain labels, because a name that looks
   * clickable and does nothing is worse than a label.
   */
  onSelectStep?: (stepName: string) => void;
  /**
   * A summary of the step for the host to supply — when it ran, how long it
   * took. Given, it becomes the first tab ("Overview") of the same strip as the
   * step's evidence, so the evidence is not pushed down by facts that are read
   * once. Omitted, there is no such tab: the run page's rows already show those
   * facts, and a tab repeating them would be noise.
   */
  overview?: ReactNode;
}

export function StepInspector({
  pipelineId,
  executionId,
  step,
  defaultTab,
  onTabChange,
  onSelectStep,
  overview,
}: StepInspectorProps) {
  const { t } = useI18n('workflows');
  const { canReadLogs } = usePipelinePermissions();
  const live = RUNNING_STATUSES.has(step.status);

  // `discover: true` is required, not an optimisation to skip. A step's manifest
  // only lists documents the node itself reported; media produced *for* the step
  // by an AWS service — MediaConvert proxies, extracted frames, WebVTT tracks —
  // is written straight to the execution prefix and appears in no manifest. Without
  // discovery the inspector showed a video step's JSON and none of its actual video
  // or frames, which is the opposite of the point of this surface.
  //
  // The cost is one ListObjectsV2 per step, and it is bounded by intent: this
  // component mounts only when an operator expands a specific step's disclosure,
  // never for every row of the timeline.
  const { data, isLoading, error } = useStepArtifacts(pipelineId, executionId, step.stepName, {
    attempt: step.attempt,
    discover: true,
  });

  // Derived from `data` itself so the arrays are referentially stable — a fresh
  // `?? []` on every render would defeat the memo below.
  const documents = useMemo(() => data?.documents ?? [], [data]);
  const upstream = useMemo(() => data?.upstream ?? [], [data]);

  const hasOverview = overview !== undefined;
  const tabs = useMemo(
    () => buildTabs({ documents, upstreamCount: upstream.length, canReadLogs, hasOverview }),
    [documents, upstream.length, canReadLogs, hasOverview]
  );
  // Whether the step has any evidence of its own, the overview aside.
  const hasEvidence = tabs.some((tab) => tab.kind !== 'overview');

  // Controlled selection, so `defaultTab` is honoured only when the tab exists.
  const [selected, setSelected] = useState<string | undefined>(undefined);
  const active = selected ?? resolveActiveTab(tabs, defaultTab);
  // The file shown in the Files tab: the reader's pick, else the one a link named.
  const [selectedFile, setSelectedFile] = useState<string | undefined>(undefined);
  const requestedFile = selectedFile ?? (isFileId(defaultTab) ? defaultTab : undefined);

  // The overview needs nothing from the network, so it is never held back by
  // the evidence: it shows while the documents load, and when there are none.
  if (isLoading) {
    return (
      <div className="space-y-2">
        {overview}
        <div className="flex items-center gap-2 py-3 text-sm text-text-secondary">
          <Spinner size="sm" />
          {t('PIPELINES.EXECUTIONS.DETAIL.INSPECTOR_LOADING')}
        </div>
      </div>
    );
  }

  if (!hasEvidence) {
    return (
      <div className="space-y-2">
        {overview}
        <p className="py-2 text-sm text-text-secondary" data-testid="inspector-nothing">
          {error
            ? t('PIPELINES.EXECUTIONS.DETAIL.INSPECTOR_ERROR')
            : t('PIPELINES.EXECUTIONS.DETAIL.INSPECTOR_EMPTY')}
        </p>
      </div>
    );
  }

  return (
    <div data-testid="step-inspector">
      <RetentionNotice data={data} />
      <Tabs
        selectedKey={active}
        onSelectionChange={(key) => {
          const id = String(key);
          setSelected(id);
          const tab = tabs.find((candidate) => candidate.id === id);
          // Opening Files reports the file on show, so the link names it.
          const file = tab?.kind === 'files' ? resolveActiveFile(tab.files, requestedFile) : null;
          onTabChange?.(file?.id ?? id);
        }}
      >
        <TabList
          aria-label={t('PIPELINES.EXECUTIONS.DETAIL.INSPECTOR_TABS')}
          // The inspector lives inside a narrow panel: without wrapping, a step
          // with every singular document runs the strip past the panel edge.
          className="flex-wrap"
        >
          {tabs.map((tab) => (
            <Tab
              key={tab.id}
              id={tab.id}
              data-testid={`inspector-tab-${tab.id}`}
              // Tighter than the 16px default: a step with all seven documents
              // then fits on one row of the run panel (measured on dev4, where
              // the seventh tab wrapped by 16px).
              className="px-3!"
            >
              <span className="inline-flex items-center gap-1.5">
                <TabIcon tab={tab} />
                <TabLabel tab={tab} />
              </span>
            </Tab>
          ))}
        </TabList>

        {tabs.map((tab) => (
          <TabPanel key={tab.id} id={tab.id}>
            {tab.kind === 'overview' ? (
              overview
            ) : tab.kind === 'logs' ? (
              <StepLogViewer
                pipelineId={pipelineId}
                executionId={executionId}
                stepName={step.stepName}
                attempt={step.attempt}
                live={live}
                // RAC unmounts inactive panels, so opening the inspector on a
                // document tab never triggers a CloudWatch call. The explicit
                // gate makes that guarantee independent of that behaviour.
                enabled={active === tab.id}
              />
            ) : tab.kind === 'upstream' ? (
              <UpstreamList upstream={upstream} onSelectStep={onSelectStep} />
            ) : tab.kind === 'files' ? (
              <FilesView
                files={tab.files}
                active={resolveActiveFile(tab.files, requestedFile)}
                onSelect={(fileId) => {
                  setSelectedFile(fileId);
                  onTabChange?.(fileId);
                }}
              />
            ) : (
              <>
                {tab.document.role === 'calls' ? (
                  <CallsRenderer document={tab.document} />
                ) : tab.document.role === 'output' ? (
                  <OutputDocument document={tab.document} alias={data?.alias} />
                ) : (
                  <DocumentRenderer document={tab.document} />
                )}
              </>
            )}
          </TabPanel>
        ))}
      </Tabs>
    </div>
  );
}

// Tab chrome

function TabIcon({ tab }: { tab: InspectorTab }) {
  if (tab.kind === 'overview') return <Info size={13} aria-hidden="true" />;
  if (tab.kind === 'logs') return <ScrollText size={13} aria-hidden="true" />;
  if (tab.kind === 'upstream') return <ArrowUpRight size={13} aria-hidden="true" />;
  if (tab.kind === 'files') return <Files size={13} aria-hidden="true" />;
  return <FileText size={13} aria-hidden="true" />;
}

function TabLabel({ tab }: { tab: InspectorTab }) {
  const { t } = useI18n('workflows');
  if (tab.kind === 'overview') return <>{t('PIPELINES.EXECUTIONS.DETAIL.OVERVIEW_TAB')}</>;
  if (tab.kind === 'logs') return <>{t('PIPELINES.EXECUTIONS.DETAIL.LOGS_TITLE')}</>;
  if (tab.kind === 'upstream') return <>{t('PIPELINES.EXECUTIONS.DETAIL.UPSTREAM')}</>;
  if (tab.kind === 'files') {
    return (
      <>
        {t('PIPELINES.EXECUTIONS.DETAIL.FILES_TAB')}
        <span className="tabular-nums text-text-secondary">{tab.files.length}</span>
      </>
    );
  }
  // The singular roles (output, config, metadata, ...) appear at most once per
  // step, so the role name identifies them. Produced files never reach here:
  // they are listed by filename under the Files tab.
  const key = documentLabelKey(tab.document.role);
  // An unknown role keeps the server's label rather than rendering a raw i18n
  // key at the user.
  return <>{key ? t(key) : tab.document.label}</>;
}

// Sub-views

/**
 * "This step recorded documents, but they are gone now" — distinct from
 * "this step produced nothing", which needs no notice at all.
 */
function RetentionNotice({ data }: { data: StepArtifactsResponse | undefined }) {
  const { t } = useI18n('workflows');
  if (!data || data.retained) return null;
  return (
    <p
      className="mb-2 rounded-md border border-dashed border-border px-2 py-1.5 text-xs text-text-secondary"
      role="note"
      data-testid="documents-not-retained"
    >
      {t('PIPELINES.EXECUTIONS.DETAIL.DOCUMENTS_NOT_RETAINED')}
    </p>
  );
}

/**
 * Where this step's input came from. For every node but the entry node the
 * "input" IS the upstream step's output, so naming the upstream steps is more
 * honest than duplicating their payload here.
 */
function UpstreamList({
  upstream,
  onSelectStep,
}: {
  upstream: Array<{ alias: string; stepName: string }>;
  onSelectStep?: (stepName: string) => void;
}) {
  const { t } = useI18n('workflows');
  return (
    <div className="space-y-1" data-testid="inspector-upstream">
      <p className="text-xs text-text-secondary">
        {t('PIPELINES.EXECUTIONS.DETAIL.UPSTREAM_HINT')}
      </p>
      <ul className="flex flex-wrap gap-1.5">
        {upstream.map((entry) => (
          <li key={entry.stepName}>
            {onSelectStep ? (
              // The input of this step IS that step's output, so the useful
              // move from here is to go and read it.
              <button
                type="button"
                onClick={() => onSelectStep(entry.stepName)}
                className="inline-flex items-center gap-1 rounded-lg border border-border px-2 py-0.5 text-xs text-primary transition-colors hover:bg-surface-bg-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
                aria-label={t('PIPELINES.EXECUTIONS.DETAIL.UPSTREAM_GO', {
                  step: entry.alias || entry.stepName,
                })}
                data-testid="upstream-link"
              >
                {entry.alias || entry.stepName}
                <ArrowUpRight size={12} aria-hidden="true" />
              </button>
            ) : (
              <Badge variant="default">{entry.alias || entry.stepName}</Badge>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}

/**
 * Every file the step produced, as a list with one preview.
 *
 * A step can produce dozens of files. Each used to be a tab, named by filename,
 * which wrapped the tab strip over several rows and left Logs behind all of
 * them. Here they are one scrolling list — name, type, size — and the selected
 * one is rendered below by the same `DocumentRenderer` every other document
 * uses, so a frame is an image and a proxy is a player exactly as before.
 */
function FilesView({
  files,
  active,
  onSelect,
}: {
  files: InspectorFile[];
  active: InspectorFile | undefined;
  onSelect: (fileId: string) => void;
}) {
  const { t } = useI18n('workflows');
  return (
    <div className="space-y-2" data-testid="inspector-files">
      <ul
        className="max-h-40 overflow-y-auto rounded-md border border-border"
        aria-label={t('PIPELINES.EXECUTIONS.DETAIL.FILES_LIST')}
      >
        {files.map((file) => {
          const current = file.id === active?.id;
          const size = formatBytes(file.document.sizeBytes);
          return (
            <li key={file.id}>
              <button
                type="button"
                onClick={() => onSelect(file.id)}
                aria-current={current ? 'true' : undefined}
                className={clsx(
                  'flex w-full items-center gap-2 px-2 py-1 text-left text-xs transition-colors',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[var(--color-primary)]',
                  current
                    ? 'bg-surface-bg-hover font-medium text-text'
                    : 'text-text-secondary hover:bg-surface-bg-hover hover:text-text'
                )}
                data-testid="inspector-file"
              >
                <span className="min-w-0 flex-1 truncate font-mono" title={fileName(file.document)}>
                  {fileName(file.document)}
                </span>
                <span className="shrink-0 text-text-tertiary">{file.document.kind}</span>
                {size && <span className="shrink-0 tabular-nums text-text-tertiary">{size}</span>}
              </button>
            </li>
          );
        })}
      </ul>
      {active && (
        // Keyed by file, so a player or an image never carries over from the
        // previous selection while the next one loads.
        <DocumentRenderer key={active.id} document={active.document} />
      )}
    </div>
  );
}

/** The most fields the Fields view lists (the resolver walk is bounded the same way). */
const REFERENCEABLE_LIMIT = 80;

type OutputView = 'json' | 'fields';

/**
 * A step's output, readable two ways from ONE place.
 *
 * `JSON` is the document as written, in the editor. `Fields` is the same output
 * as a list of the fields another node can reference — name, type, the value
 * this run produced — each with a button that copies the exact
 * `{{nodes.<alias>.output.<path>}}` syntax.
 *
 * The field list used to be a second block under the JSON ("Use in another
 * node"). It repeated the output directly above it and pushed everything else
 * down, on a screen that is for reading what a run did. As a view of the output
 * it costs nothing until it is asked for.
 *
 * The switch is offered only when there is something to reference: an inline
 * JSON output (an oversize one arrives as a link and is not parsed here) from a
 * step whose alias is known — never a guessed reference.
 */
function OutputDocument({ document, alias }: { document: StepDocument; alias?: string | null }) {
  const { t } = useI18n('workflows');
  const [view, setView] = useState<OutputView>('json');
  const paths = useMemo(
    () => (alias ? referenceablePaths(document.inline, { limit: REFERENCEABLE_LIMIT }) : []),
    [alias, document.inline]
  );

  if (!alias || paths.length === 0) return <DocumentRenderer document={document} />;

  return (
    <div className="space-y-2">
      <SegmentedGroup
        aria-label={t('PIPELINES.EXECUTIONS.DETAIL.OUTPUT_VIEW')}
        value={view}
        onChange={(value) => setView(value as OutputView)}
        className="w-fit"
      >
        <Segment value="json" className="px-2 py-0.5 text-xs" data-testid="output-view-json">
          {t('PIPELINES.EXECUTIONS.DETAIL.OUTPUT_VIEW_JSON')}
        </Segment>
        <Segment value="fields" className="px-2 py-0.5 text-xs" data-testid="output-view-fields">
          {t('PIPELINES.EXECUTIONS.DETAIL.OUTPUT_VIEW_FIELDS')}
        </Segment>
      </SegmentedGroup>

      {view === 'json' ? (
        <DocumentRenderer document={document} />
      ) : (
        <div data-testid="referenceable-fields">
          <p className="text-[11px] text-text-secondary">
            {t('PIPELINES.EXECUTIONS.DETAIL.REFERENCEABLE_HINT', { alias })}
          </p>
          <ul className="mt-1 max-h-96 overflow-y-auto rounded-md border border-border px-2 py-1">
            {paths.map((p) => {
              const depth = p.path.split('.').length - 1;
              return (
                <li
                  key={p.path}
                  className="flex items-center gap-2 py-0.5"
                  style={{ paddingLeft: depth * 12 }}
                >
                  <code className="min-w-0 truncate font-mono text-[11px] text-text">
                    {p.path.split('.').pop()}
                  </code>
                  <span className="font-mono text-[10px] text-text-tertiary">{p.type}</span>
                  <span className="min-w-0 flex-1 truncate font-mono text-[10px] text-text-secondary">
                    {p.sample}
                  </span>
                  <CopyReferenceButton reference={nodeReference(alias, p.path)} />
                </li>
              );
            })}
          </ul>
          {paths.length >= REFERENCEABLE_LIMIT && (
            <p className="mt-1 text-[10px] text-text-tertiary">
              {t('PIPELINES.EXECUTIONS.DETAIL.REFERENCEABLE_MORE', { count: REFERENCEABLE_LIMIT })}
            </p>
          )}
        </div>
      )}
    </div>
  );
}
