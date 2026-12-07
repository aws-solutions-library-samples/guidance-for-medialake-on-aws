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

import { useMemo, useState } from 'react';
import { FileText, ArrowUpRight, ScrollText } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Badge, Spinner, Tab, TabList, TabPanel, Tabs } from '@/shared/components/ui/primitives';
import { usePipelinePermissions } from '@/authorization/hooks/usePipelinePermissions';
import { useStepArtifacts, type StepArtifactsResponse } from '../api/executions';
import { DocumentRenderer } from './DocumentRenderer';
import { CallsRenderer } from './CallsRenderer';
import { StepLogViewer } from './StepLogViewer';
import { nodeReference, referenceablePaths } from '@/features/workflow-canvas/utils/nodeReference';
import { CopyReferenceButton } from '@/features/workflow-canvas/components/CopyReferenceButton';
import {
  buildTabs,
  documentLabelKey,
  resolveActiveTab,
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
  /** Called whenever the visible tab changes, so a container can sync the URL. */
  onTabChange?: (tabId: string) => void;
}

export function StepInspector({
  pipelineId,
  executionId,
  step,
  defaultTab,
  onTabChange,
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

  const tabs = useMemo(
    () => buildTabs({ documents, upstreamCount: upstream.length, canReadLogs }),
    [documents, upstream.length, canReadLogs]
  );

  // Controlled selection, so `defaultTab` is honoured only when the tab exists.
  const [selected, setSelected] = useState<string | undefined>(undefined);
  const active = selected ?? resolveActiveTab(tabs, defaultTab);

  if (isLoading) {
    return (
      <div className="flex items-center gap-2 py-3 text-sm text-text-secondary">
        <Spinner size="sm" />
        {t('PIPELINES.EXECUTIONS.DETAIL.INSPECTOR_LOADING')}
      </div>
    );
  }

  if (tabs.length === 0) {
    return (
      <p className="py-2 text-sm text-text-secondary" data-testid="inspector-nothing">
        {error
          ? t('PIPELINES.EXECUTIONS.DETAIL.INSPECTOR_ERROR')
          : t('PIPELINES.EXECUTIONS.DETAIL.INSPECTOR_EMPTY')}
      </p>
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
          onTabChange?.(id);
        }}
      >
        <TabList
          aria-label={t('PIPELINES.EXECUTIONS.DETAIL.INSPECTOR_TABS')}
          // A step can carry many artifact tabs and the inspector lives inside
          // a drawer: without wrapping, the strip runs past the modal edge and
          // the far tabs are unreachable.
          className="flex-wrap"
        >
          {tabs.map((tab) => (
            <Tab key={tab.id} id={tab.id} data-testid={`inspector-tab-${tab.id}`}>
              <span className="inline-flex items-center gap-1.5">
                <TabIcon tab={tab} />
                <TabLabel tab={tab} />
              </span>
            </Tab>
          ))}
        </TabList>

        {tabs.map((tab) => (
          <TabPanel key={tab.id} id={tab.id}>
            {tab.kind === 'logs' ? (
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
              <UpstreamList upstream={upstream} />
            ) : (
              <>
                {tab.document.role === 'calls' ? (
                  <CallsRenderer document={tab.document} />
                ) : (
                  <DocumentRenderer document={tab.document} />
                )}
                {tab.document.role === 'output' && data?.alias && (
                  <ReferenceableFields alias={data.alias} output={tab.document.inline} />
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
  if (tab.kind === 'logs') return <ScrollText size={13} aria-hidden="true" />;
  if (tab.kind === 'upstream') return <ArrowUpRight size={13} aria-hidden="true" />;
  return <FileText size={13} aria-hidden="true" />;
}

function TabLabel({ tab }: { tab: InspectorTab }) {
  const { t } = useI18n('workflows');
  if (tab.kind === 'logs') return <>{t('PIPELINES.EXECUTIONS.DETAIL.LOGS_TITLE')}</>;
  if (tab.kind === 'upstream') return <>{t('PIPELINES.EXECUTIONS.DETAIL.UPSTREAM')}</>;
  // The singular roles (output, config, metadata, ...) appear at most once per
  // step, so the role name identifies them. `artifact` is the opposite: a step can
  // produce dozens — a video proxy, a carrier, every extracted frame — and naming
  // them all "Artifact" produced 17 indistinguishable tabs, which is unusable even
  // though every tab worked. Prefer the server's own label there, which is the
  // filename.
  if (tab.document.role === 'artifact' && tab.document.label) {
    return <>{tab.document.label}</>;
  }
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
function UpstreamList({ upstream }: { upstream: Array<{ alias: string; stepName: string }> }) {
  const { t } = useI18n('workflows');
  return (
    <div className="space-y-1" data-testid="inspector-upstream">
      <p className="text-xs text-text-secondary">
        {t('PIPELINES.EXECUTIONS.DETAIL.UPSTREAM_HINT')}
      </p>
      <ul className="flex flex-wrap gap-1.5">
        {upstream.map((entry) => (
          <li key={entry.stepName}>
            <Badge variant="default">{entry.alias || entry.stepName}</Badge>
          </li>
        ))}
      </ul>
    </div>
  );
}

/**
 * "Use in another node" — every field of this output another node can reference,
 * with the value this run produced and a button that copies the exact
 * `{{nodes.<alias>.output.<path>}}` syntax. Only for an inline JSON output: an
 * oversize one arrives as a download link and is not parsed here.
 */
const REFERENCEABLE_LIMIT = 80;

function ReferenceableFields({ alias, output }: { alias: string; output: unknown }) {
  const { t } = useI18n('workflows');
  const paths = useMemo(() => referenceablePaths(output, { limit: REFERENCEABLE_LIMIT }), [output]);
  if (paths.length === 0) return null;
  return (
    <details
      className="mt-2 rounded-md border border-border px-2 py-1.5"
      data-testid="referenceable-fields"
      open
    >
      <summary className="cursor-pointer text-xs font-medium text-text">
        {t('PIPELINES.EXECUTIONS.DETAIL.REFERENCEABLE_TITLE')}
      </summary>
      <p className="mt-1 text-[11px] text-text-secondary">
        {t('PIPELINES.EXECUTIONS.DETAIL.REFERENCEABLE_HINT', { alias })}
      </p>
      <ul className="mt-1 max-h-64 overflow-y-auto">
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
    </details>
  );
}
