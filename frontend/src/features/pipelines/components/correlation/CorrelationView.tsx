/**
 * CorrelationView — one run chain: the runs a producer started, the consumers those
 * started, and what the whole thing cost.
 *
 * The view never guesses an edge. It draws what the server resolved and says, in
 * words, what it could not: `unresolvedEdges`, `danglingCauses`, `truncated`. A
 * run chain that is still running is labelled as such rather than presented as done.
 * Graph and table are two renderings of one model; the toggle changes the shape,
 * not the facts. Clicking a run opens the existing execution drawer — this view
 * adds the relationships, not a second run detail.
 */

import { useCallback, useMemo, useState } from 'react';
import { ReactFlowProvider } from '@xyflow/react';
import { Link } from '@tanstack/react-router';
import { GitBranch, Radio, RefreshCw } from 'lucide-react';
import { useI18n } from '@/i18n';
import {
  Badge,
  Button,
  Dialog,
  Segment,
  SegmentedGroup,
  Spinner,
  Surface,
} from '@/shared/components/ui/primitives';
import { usePipelinePermissions } from '@/authorization/hooks/usePipelinePermissions';
import {
  useCorrelationGraph,
  useCorrelationLive,
  type CorrelationGraph,
} from '../../api/correlations';
import { ExecutionDetail } from '../ExecutionDetail';
import { CorrelationCostPanel } from './CorrelationCostPanel';
import { CorrelationGraphCanvas } from './CorrelationGraphCanvas';
import { CorrelationTable } from './CorrelationTable';
import { COLLAPSE_THRESHOLD } from './correlationGraphModel';

export interface CorrelationViewProps {
  correlationId: string;
  /**
   * Deep link: the run the reader came from. It is OUTLINED in the graph and the
   * table, not opened: "View run chain" is pressed from that run's own panel, so
   * opening the panel again covered the chain the reader had asked to see — and
   * its "View run chain" button led straight back here.
   */
  initialExecutionId?: string;
  /** Deep link: start in the graph or the table. Unset picks by chain size. */
  initialView?: 'graph' | 'table';
}

export function CorrelationView({
  correlationId,
  initialExecutionId,
  initialView,
}: CorrelationViewProps) {
  const { t } = useI18n(['workflows', 'common']);
  const { canViewCosts } = usePipelinePermissions();
  const { data, isLoading, error, refetch, isFetching } = useCorrelationGraph(correlationId);
  const live = useCorrelationLive(correlationId);

  // The reader's own choice of view, once they make one. Until then the view
  // follows the chain: a graph of one run is a single box in an empty frame, so a
  // one-run chain opens as the table.
  const [viewChoice, setViewChoice] = useState<'graph' | 'table' | null>(initialView ?? null);
  const [openExecutionId, setOpenExecutionId] = useState<string | null>(null);
  // The run to mark: the open one, else the one the link named.
  const markedExecutionId = openExecutionId ?? initialExecutionId ?? null;
  const [expandedGroups, setExpandedGroups] = useState<ReadonlySet<string>>(() => new Set());

  const onExpandGroup = useCallback((groupId: string) => {
    setExpandedGroups((prev) => new Set([...prev, groupId]));
  }, []);

  if (isLoading) {
    return (
      <div className="flex items-center gap-2 py-8 text-sm text-text-secondary" role="status">
        <Spinner size="sm" />
        {t('PIPELINES.CORRELATIONS.LOADING')}
      </div>
    );
  }
  if (error || !data) {
    return (
      <Surface variant="card">
        <Surface.Body>
          <p className="text-sm text-text-secondary" data-testid="correlation-missing">
            {t('PIPELINES.CORRELATIONS.NOT_FOUND', { correlationId })}
          </p>
        </Surface.Body>
      </Surface>
    );
  }

  const view = viewChoice ?? (data.counts.executions <= 1 ? 'table' : 'graph');

  return (
    <div className="space-y-4" data-testid="correlation-view">
      <Header
        graph={data}
        isLive={live.isLive}
        showPaused={live.showPausedIndicator}
        isFetching={isFetching}
        onRefresh={() => void refetch()}
        view={view}
        onViewChange={setViewChoice}
      />
      <CompletenessNotice graph={data} />

      {view === 'graph' ? (
        <Surface variant="card" className="overflow-hidden">
          <div className="h-[60vh] min-h-[360px]" data-testid="correlation-canvas">
            <ReactFlowProvider>
              <CorrelationGraphCanvas
                graph={data}
                selectedExecutionId={markedExecutionId}
                onSelectExecution={setOpenExecutionId}
                expandedGroups={expandedGroups}
                onExpandGroup={onExpandGroup}
              />
            </ReactFlowProvider>
          </div>
        </Surface>
      ) : (
        <CorrelationTable
          graph={data}
          selectedExecutionId={markedExecutionId}
          onSelectExecution={setOpenExecutionId}
        />
      )}

      {canViewCosts && <CorrelationCostPanel correlationId={correlationId} />}

      <Dialog
        isOpen={openExecutionId !== null}
        onClose={() => setOpenExecutionId(null)}
        placement="right"
        size="wide"
        aria-label={t('PIPELINES.EXECUTIONS.DETAIL.TITLE')}
      >
        {openExecutionId && (
          <ExecutionDetail
            executionId={openExecutionId}
            layout="drawer"
            onClose={() => setOpenExecutionId(null)}
          />
        )}
      </Dialog>
    </div>
  );
}

function Header({
  graph,
  isLive,
  showPaused,
  isFetching,
  onRefresh,
  view,
  onViewChange,
}: {
  graph: CorrelationGraph;
  isLive: boolean;
  showPaused: boolean;
  isFetching: boolean;
  onRefresh: () => void;
  view: 'graph' | 'table';
  onViewChange: (view: 'graph' | 'table') => void;
}) {
  const { t } = useI18n('workflows');
  const running = graph.counts.byStatus.running ?? 0;
  const failed = (graph.counts.byStatus.failed ?? 0) + (graph.counts.byStatus.timed_out ?? 0);
  const rootNode = useMemo(
    () => graph.nodes.find((n) => n.executionId === graph.roots[0]),
    [graph]
  );

  return (
    <Surface variant="card">
      <Surface.Body>
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="text-base font-medium text-text">
                {t('PIPELINES.CORRELATIONS.SUMMARY', { count: graph.counts.executions })}
              </h2>
              {graph.final ? (
                <Badge variant="default" data-testid="correlation-final">
                  {t('PIPELINES.CORRELATIONS.FINAL')}
                </Badge>
              ) : (
                <Badge variant="primary" data-testid="correlation-in-progress">
                  {running > 0 && <Spinner size="sm" className="mr-1.5" />}
                  {t('PIPELINES.CORRELATIONS.IN_PROGRESS', { count: running })}
                </Badge>
              )}
              {failed > 0 && (
                <Badge variant="danger">
                  {t('PIPELINES.CORRELATIONS.FAILED', { count: failed })}
                </Badge>
              )}
              {/* Whether updates are arriving — only while there is something left
                  to arrive. On a finished chain "Live" sat beside "Complete" and
                  the two read as a contradiction. */}
              {!graph.final && (
                <span
                  className="inline-flex items-center gap-1 text-xs text-text-secondary"
                  data-testid={isLive ? 'correlation-live' : 'correlation-paused'}
                  title={
                    isLive ? t('PIPELINES.CORRELATIONS.LIVE') : t('PIPELINES.CORRELATIONS.PAUSED')
                  }
                >
                  <Radio
                    size={12}
                    aria-hidden="true"
                    className={isLive ? 'text-success' : 'text-text-secondary'}
                  />
                  {isLive
                    ? t('PIPELINES.CORRELATIONS.LIVE')
                    : showPaused
                      ? t('PIPELINES.CORRELATIONS.PAUSED')
                      : null}
                </span>
              )}
            </div>
            <p className="mt-1 truncate font-mono text-xs text-text-secondary">
              {t('PIPELINES.CORRELATIONS.ID', { correlationId: graph.correlationId })}
            </p>
            {rootNode && (
              <p className="mt-1 text-xs text-text-secondary">
                {t('PIPELINES.CORRELATIONS.ROOT', {
                  pipeline: rootNode.pipelineName ?? rootNode.pipelineId ?? rootNode.executionId,
                })}
                {rootNode.pipelineId && (
                  <Link
                    to="/workflows/canvas/$pipelineId"
                    params={{ pipelineId: rootNode.pipelineId }}
                    search={{ executionId: rootNode.executionId }}
                    className="ml-2 inline-flex items-center gap-1 text-primary hover:underline"
                  >
                    <GitBranch size={12} aria-hidden="true" />
                    {t('PIPELINES.EXECUTIONS.DETAIL.VIEW_ON_CANVAS')}
                  </Link>
                )}
              </p>
            )}
          </div>
          <div className="flex items-center gap-2">
            <SegmentedGroup
              aria-label={t('PIPELINES.CORRELATIONS.VIEW_TOGGLE')}
              value={view}
              onChange={(value) => onViewChange(value as 'graph' | 'table')}
            >
              {/* A segment has no padding of its own (callers size it), and with
                  none the two labels ran together as "GraphTable". */}
              <Segment value="graph" className="px-2.5 py-1 text-sm">
                {t('PIPELINES.CORRELATIONS.VIEW_GRAPH')}
              </Segment>
              <Segment value="table" className="px-2.5 py-1 text-sm">
                {t('PIPELINES.CORRELATIONS.VIEW_TABLE')}
              </Segment>
            </SegmentedGroup>
            <Button
              size="sm"
              variant="ghost"
              isIconOnly
              onPress={onRefresh}
              isDisabled={isFetching}
              aria-label={t('PIPELINES.CORRELATIONS.REFRESH')}
            >
              <RefreshCw
                size={14}
                aria-hidden="true"
                className={isFetching ? 'animate-spin' : ''}
              />
            </Button>
          </div>
        </div>
      </Surface.Body>
    </Surface>
  );
}

/**
 * Says, in words, what the picture could not show. A graph with no notice is a
 * graph the server vouches for; anything less is stated rather than implied.
 */
function CompletenessNotice({ graph }: { graph: CorrelationGraph }) {
  const { t } = useI18n('workflows');
  const notices: Array<{ id: string; text: string }> = [];
  if (graph.truncated) {
    notices.push({ id: 'truncated', text: t('PIPELINES.CORRELATIONS.NOTICE_TRUNCATED') });
  }
  if (graph.unresolvedEdges > 0) {
    notices.push({
      id: 'unresolved',
      text: t('PIPELINES.CORRELATIONS.NOTICE_UNRESOLVED', { count: graph.unresolvedEdges }),
    });
  }
  if (graph.danglingCauses.length > 0) {
    notices.push({
      id: 'dangling',
      text: t('PIPELINES.CORRELATIONS.NOTICE_DANGLING', { count: graph.danglingCauses.length }),
    });
  }
  if (graph.nodes.length > COLLAPSE_THRESHOLD) {
    notices.push({
      id: 'collapsed',
      text: t('PIPELINES.CORRELATIONS.NOTICE_COLLAPSED', { threshold: COLLAPSE_THRESHOLD }),
    });
  }
  if (notices.length === 0) return null;
  return (
    <ul className="space-y-1" data-testid="correlation-notices">
      {notices.map((notice) => (
        <li
          key={notice.id}
          role="note"
          data-testid={`correlation-notice-${notice.id}`}
          className="rounded-md border border-dashed border-border px-3 py-2 text-xs text-text-secondary"
        >
          {notice.text}
        </li>
      ))}
    </ul>
  );
}
