/**
 * NodePanel — the node settings panel.
 *
 * A centered `Dialog size="panel"` named by the step name. It fetches the node version,
 * then mounts the body keyed by the step and its version, so a draft never outlives the
 * node it was built from. The body owns the draft (`usePanelDraft`): every edit goes to
 * the draft, and Save validates it, confirms removed links, and commits fields, pins,
 * the version and preset lineage to the canvas in one undo step (`applyPanelCommit`).
 * Nothing reaches the server until the pipeline is saved.
 *
 * Close, Cancel, Escape and an overlay click ask first when the draft has unsaved
 * changes. Save and Close are disabled while a confirm is pending, so a second press
 * cannot queue a second dialog.
 */

import { useEffect, useId, useRef, useState } from 'react';
import type { Key } from 'react-aria-components';
import { AlertCircle, BookOpen, SlidersHorizontal, Timer } from 'lucide-react';
import {
  Button,
  Dialog,
  FieldBox,
  Spinner,
  Tab,
  TabList,
  TabPanel,
  Tabs,
  ControlSizeProvider,
} from '@/shared/components/ui/primitives';
import { confirm } from '@/shared/components/feedback';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { useNodeVersion } from '../../api/nodeHooks';
import {
  formParameters,
  nodeVersionParameters,
  parameterDefaults,
  type NodeVersion,
} from '../../api/nodeTypes';
import { useNodeUpdateAvailabilityContext } from '../../context/nodeUpdateAvailabilityContext';
import { useWorkflowActions, useWorkflowStore } from '../../store';
import { useNodeSaveIssues } from '../../store/saveIssuesStore';
import { clearServerIssue, placeServerIssues, stepWireField } from './serverIssues';
import type { NodeData } from '../../types';
import { isFaceField, pinnableFields } from '../../utils/faceFields';
import { firstSentence } from '../../utils/firstSentence';
import { manifestAwareT } from '../../utils/manifestText';
import { useSelectable } from '@/features/ai/models/api/aliasHooks';
import { usePipeline } from '@/features/pipelines/api';
import {
  capabilityEffects,
  hasCapabilityBindings,
  narrowOptions,
  syncProblem,
  type CapabilityEffects,
} from '../../utils/modelCapabilities';
import {
  localizeParameters,
  localizeVersion,
  manifestNamespace,
  useManifestLanguage,
} from '../../utils/localizedManifestText';
import { effectiveAlias } from '../../utils/reAlias';
import {
  countReferences,
  referenceFindings,
  type ReferenceGraphNode,
} from '../../utils/referenceStatus';
import { WebhookTriggerSection } from '@/features/webhooks';
import { subjectGroup } from '../../utils/subjectReferences';
import type { FieldControlHandle } from '../FieldControl';
import { collectUpstream } from '../ReferencePicker';
import { LastRunContext } from '../../context/lastRunContext';
import { PresetPicker } from '../presets/PresetPicker';
import { PresetProvenanceChip } from '../presets/PresetProvenanceChip';
import { SaveAsPresetDialog } from '../presets/SaveAsPresetDialog';
import { DocsTab, type DocsView } from './DocsTab';
import { NodePanelHeader } from './NodePanelHeader';
import { ErrorSummary, PanelFooter, type SummaryProblem } from './PanelFooter';
import { ParameterForm } from './ParameterForm';
import {
  changedFromDefault,
  changedStepSettings,
  sameValue,
  type PanelNodeData,
} from './panelDraft';
import { rewireNotes } from './rewire';
import { SETTINGS_REQUIRED_GROUP, SettingsTab, type FailureState } from './SettingsTab';
import { isEmptyPlan, planPanelCommit } from './panelCommit';
import { assignTiers, groupOf, REQUIRED_GROUP } from './parameterTiers';
import { usePanelDraft } from './usePanelDraft';
import { useNodeVersionUpdate, type ConfirmedUpdate } from '../../hooks/useNodeVersionUpdate';
import { STEP_ALIAS_KEY, STEP_LABEL_KEY, validatePanel, validateStep } from './validatePanel';

export interface NodePanelProps {
  isOpen: boolean;
  onClose: () => void;
  /** The canvas node (step) the panel edits. */
  instanceId: string;
  /** The open pipeline's id; absent before its first save. */
  pipelineId?: string;
  /** The pipeline came from a template: keeps tenant-origin preset lineage unasserted. */
  isImported?: boolean;
}

export function NodePanel({ isOpen, onClose, instanceId, pipelineId, isImported }: NodePanelProps) {
  const { t } = useI18n(['workflows', 'common']);
  const titleId = useId();
  const data = useWorkflowStore((s) => s.nodes.find((n) => n.id === instanceId)?.data) as
    NodeData | undefined;
  const nodeType = data?.nodeId ?? '';
  const version = data?.version ?? '';
  const query = useNodeVersion(nodeType, version);
  // The body registers its discard check here, so Escape and an overlay click go through it.
  const requestClose = useRef<() => void>(onClose);

  useEffect(() => {
    if (query.isError) logger.error('Node panel: version fetch failed', { nodeType, version });
  }, [query.isError, nodeType, version]);

  let body;
  if (!data) {
    body = null;
  } else if (query.isLoading) {
    body = (
      <div className="flex flex-1 flex-col items-center justify-center gap-2">
        <h2 id={titleId} className="sr-only">
          {data.label}
        </h2>
        <Spinner size="lg" label={t('NODE_PANEL.LOADING')} />
      </div>
    );
  } else if (query.isError || !query.data) {
    body = (
      <div className="flex flex-1 flex-col items-center justify-center gap-3 text-danger">
        <h2 id={titleId} className="sr-only">
          {data.label}
        </h2>
        <AlertCircle className="h-8 w-8" aria-hidden="true" />
        <p className="text-sm">{t('NODE_PANEL.ERROR_LOADING')}</p>
        <div className="flex gap-2">
          <Button variant="outline" size="sm" onPress={() => void query.refetch()}>
            {t('NODE_PANEL.RETRY')}
          </Button>
          <Button variant="ghost" size="sm" onPress={onClose}>
            {t('NODE_PANEL.HEADER.CLOSE')}
          </Button>
        </div>
      </div>
    );
  } else {
    body = (
      <NodePanelBody
        key={`${instanceId}:${version}`}
        titleId={titleId}
        instanceId={instanceId}
        data={data}
        nodeVersion={query.data}
        pipelineId={pipelineId}
        isImported={isImported}
        onClose={onClose}
        registerClose={(fn) => {
          requestClose.current = fn;
        }}
      />
    );
  }

  return (
    <Dialog
      isOpen={isOpen}
      onClose={() => requestClose.current()}
      size="panel"
      className="flex flex-col p-0"
      aria-labelledby={titleId}
    >
      {/* Every control in the panel takes the dense size (one panel, many fields). */}
      <ControlSizeProvider size="sm">
        {/* A saved pipeline has runs to read; the reference picker can then show
            what each upstream field held in the last one. */}
        <LastRunContext.Provider value={pipelineId ? { pipelineId } : null}>
          {body}
        </LastRunContext.Provider>
      </ControlSizeProvider>
    </Dialog>
  );
}

type PanelTab = 'parameters' | 'settings' | 'docs';

const NO_CAPABILITY_EFFECTS: CapabilityEffects = { facts: new Map(), options: new Map() };

/** Nodes whose text `label` parameter only ever held the canvas name. */
const INERT_LABEL_NODES = new Set([
  'lyrics-collect',
  'lyrics-transcribe',
  'lyrics-transcribe-submit',
  'separate-speaker-channels',
  'stem-register',
  'structure-analyze-submit',
  'structure-collect',
  'transcribe-speech',
  'transcribe-speech-submit',
  'vocal-activity-regions',
]);

interface NodePanelBodyProps {
  titleId: string;
  instanceId: string;
  data: NodeData;
  nodeVersion: NodeVersion;
  pipelineId?: string;
  isImported?: boolean;
  onClose: () => void;
  registerClose: (fn: () => void) => void;
}

function NodePanelBody({
  titleId,
  instanceId,
  data,
  nodeVersion,
  pipelineId,
  isImported,
  onClose,
  registerClose,
}: NodePanelBodyProps) {
  const { t: rawT } = useI18n(['workflows', 'common']);
  const t = manifestAwareT(rawT);
  const { applyPanelCommit } = useWorkflowActions();
  const nodes = useWorkflowStore((s) => s.nodes);
  const edges = useWorkflowStore((s) => s.edges);
  const serverIssues = useNodeSaveIssues(instanceId);
  const { getNodeUpdate } = useNodeUpdateAvailabilityContext();
  // The pipeline's own retries come before the node's; read from the saved record.
  const { data: savedPipeline } = usePipeline(pipelineId ?? '', { enabled: !!pipelineId });
  const pipelineRetries =
    (savedPipeline as { configuration?: { settings?: { retryAttempts?: number | null } } })
      ?.configuration?.settings?.retryAttempts ?? null;

  const parameters = formParameters(nodeVersionParameters(nodeVersion));
  const { state, dispatch, unsaved } = usePanelDraft(data as PanelNodeData, parameters);
  const { draft } = state;

  const [tab, setTab] = useState<PanelTab>('parameters');
  const [docsView, setDocsView] = useState<DocsView>('readme');
  const [showErrors, setShowErrors] = useState(false);
  const [busy, setBusy] = useState(false);
  // A newer version staged from the Change Log, with its plan for every step of the type.
  const [staged, setStaged] = useState<ConfirmedUpdate | null>(null);
  const confirmUpdate = useNodeVersionUpdate();
  // What the panel shows: the staged version once one is staged.
  const shown = staged?.target ?? nodeVersion;
  // Its authored text in the reader's language. Display only: `shown` and
  // `state.parameters` keep the English the draft, the commit and the step name use.
  const { lang, appT } = useManifestLanguage();
  const shownText = localizeVersion(shown, lang, appT);
  const localizedParameters = localizeParameters(
    state.parameters,
    manifestNamespace(shown.nodeId, shown.version),
    lang,
    appT
  );
  // What the chosen model allows: narrowed options, facts it fixes, and
  // the inline guard. Asked for only when a parameter binds to a model capability.
  const bindsModel = hasCapabilityBindings(localizedParameters);
  const { data: embedModels } = useSelectable('embed', { enabled: bindsModel });
  const capability = bindsModel
    ? capabilityEffects(localizedParameters, draft.params, embedModels, rawT)
    : NO_CAPABILITY_EFFECTS;
  const shownParameters = narrowOptions(localizedParameters, capability.options);
  const [saveAsOpen, setSaveAsOpen] = useState(false);
  const controls = useRef(new Map<string, FieldControlHandle>());
  const pendingFocus = useRef<string | null>(null);

  // An inert `label` parameter the Step name has always overwritten: a fact until the
  // node's patch removes it.
  const inertLabel =
    INERT_LABEL_NODES.has(data.nodeId) && shownParameters.some((p) => p.name === 'label');
  const externalFacts =
    inertLabel || capability.facts.size > 0
      ? new Map([
          ...[...capability.facts].map(([name, fact]) => [name, fact.reason] as const),
          ...(inertLabel ? [['label', rawT('NODE_PANEL.SETTINGS.SET_BY_STEP_NAME')] as const] : []),
        ])
      : undefined;
  const tiers = assignTiers(shownParameters, draft.params, {
    sections: shownText.sections,
    externalFacts,
  });
  const [expanded, setExpanded] = useState<Set<Key>>(() => new Set([REQUIRED_GROUP]));
  const [settingsExpanded, setSettingsExpanded] = useState<Set<Key>>(
    () => new Set([SETTINGS_REQUIRED_GROUP])
  );

  // The graph as the references see it: this step with its draft values and alias.
  const graphNodes: ReferenceGraphNode[] = nodes.map((n) => {
    const nd = n.data as NodeData & { alias?: string; configuration?: Record<string, unknown> };
    return n.id === instanceId
      ? {
          id: n.id,
          data: {
            label: draft.step.label,
            alias: draft.step.alias,
            nodeType: nd.nodeId,
            fieldValues: draft.params,
          },
        }
      : {
          id: n.id,
          data: {
            label: nd.label,
            alias: nd.alias,
            nodeType: nd.nodeId,
            fieldValues: nd.fieldValues,
            configuration: nd.configuration,
          },
        };
  });
  const findingsFor = (name: string) =>
    referenceFindings(draft.params[name], instanceId, graphNodes, edges);
  const stepLabel = (alias: string) =>
    graphNodes.find((n) => effectiveAlias(n.data) === alias)?.data.label;
  const subject = subjectGroup(shownText.consumes, rawT);
  const fromGraph = collectUpstream(
    instanceId,
    nodes as unknown as Parameters<typeof collectUpstream>[1],
    edges
  );
  // Kept by identity while its content is the same, so parameter boxes that only read it
  // are not re-rendered by an unrelated keystroke (N5).
  const upstreamNow = subject ? [subject, ...fromGraph] : fromGraph;
  const [upstream, setUpstream] = useState(upstreamNow);
  if (!sameValue(upstream, upstreamNow)) setUpstream(upstreamNow);

  const derivedValues = new Map<string, { value: unknown; shownUnder: string }>();
  for (const [name, placement] of tiers.placements) {
    if (placement.kind === 'derived') derivedValues.set(name, placement);
  }
  const inline = bindsModel
    ? syncProblem(shownParameters, draft.params, derivedValues, embedModels, rawT)
    : null;
  const problems = [
    ...(inline ? [{ name: inline.field, message: inline.message }] : []),
    ...validatePanel({
      parameters: shownParameters,
      values: draft.params,
      configSchema: shownText.configSchema,
      tiers,
      findingsFor,
      t: rawT,
    }).filter((p) => !inline || p.name !== inline.field),
  ];
  const otherAliases = graphNodes
    .filter((n) => n.id !== instanceId)
    .map((n) => effectiveAlias(n.data));
  const stepProblems = validateStep(draft.step, otherAliases, rawT, {
    // A Lambda handler runs at most 900 s; a task-token or container step's deadline
    // is its job's, so it may be longer.
    maxTimeoutSeconds: shown.executionPattern === 'lambda' ? 900 : undefined,
  });
  const allProblems = [...problems, ...stepProblems];
  // The last pipeline save's issues for this step: one with a field shows
  // on its box from the moment the panel opens; the rest go to the summary.
  const placedIssues = placeServerIssues(
    serverIssues,
    new Set(shownParameters.map((p) => p.name)),
    rawT
  );
  const errors = {
    ...placedIssues.parameters,
    ...(showErrors ? Object.fromEntries(problems.map((p) => [p.name, p.message])) : {}),
  };
  const stepErrors = {
    ...placedIssues.step,
    ...(showErrors ? Object.fromEntries(stepProblems.map((p) => [p.name, p.message])) : {}),
  };
  const labelOf = (name: string) =>
    name === STEP_LABEL_KEY
      ? rawT('NODE_PANEL.SETTINGS.STEP_NAME')
      : name === STEP_ALIAS_KEY
        ? rawT('NODE_PANEL.SETTINGS.REFERENCE_NAME')
        : t(shownParameters.find((p) => p.name === name)?.label ?? name);
  const summaryProblems: SummaryProblem[] = [
    ...(showErrors
      ? allProblems.map((p) => ({ name: p.name, label: labelOf(p.name), message: p.message }))
      : []),
    ...placedIssues.unplaced.map((message) => ({ message })),
  ];

  const focusParameter = (name: string) => {
    if (name.startsWith('step:')) {
      setTab('settings');
      setSettingsExpanded((prev) => new Set([...prev, SETTINGS_REQUIRED_GROUP]));
      pendingFocus.current = name;
      return;
    }
    setTab('parameters');
    const group = groupOf(tiers, name);
    if (group) setExpanded((prev) => new Set([...prev, group]));
    pendingFocus.current = name;
  };

  // A jump lands once the tab is shown and the group open: try after every render
  // until focus is inside the parameter's box.
  useEffect(() => {
    const name = pendingFocus.current;
    if (!name) return;
    controls.current.get(name)?.focus();
    const box = document.querySelector(`[data-param="${CSS.escape(name)}"]`);
    if (box && box.contains(document.activeElement)) pendingFocus.current = null;
  });

  const handleClose = async () => {
    if (busy) return;
    if (unsaved === 0) {
      onClose();
      return;
    }
    setBusy(true);
    const discard = await confirm({
      title: rawT('NODE_PANEL.DISCARD.TITLE', { step: draft.step.label }),
      message: rawT('NODE_PANEL.DISCARD.MESSAGE'),
      confirmLabel: rawT('NODE_PANEL.DISCARD.CONFIRM'),
      cancelLabel: rawT('NODE_PANEL.DISCARD.KEEP'),
      tone: 'danger',
    });
    setBusy(false);
    if (discard) onClose();
  };

  useEffect(() => {
    registerClose(() => void handleClose());
  });

  const handleSave = async () => {
    if (busy) return;
    if (allProblems.length > 0) {
      setShowErrors(true);
      focusParameter(allProblems[0]!.name);
      return;
    }
    const plan = planPanelCommit({
      id: instanceId,
      baseline: state.baseline,
      draft,
      graph: { nodes, edges },
      parameters: shownParameters,
      computeType: shown.compute?.type,
      outputs: shownText.connections?.outputs,
    });
    // A staged update was planned and confirmed for every step of the type: its version
    // updates replace the draft's own, except that this step's values come from the
    // draft, not from the plan made against the stored ones.
    const confirmedEdges = new Set(staged?.plan.commit.removedEdgeIds ?? []);
    if (staged) {
      plan.versionUpdates = staged.plan.commit.versionUpdates.map((u) =>
        u.id === instanceId ? { ...u, removeParams: [], setParams: undefined } : u
      );
      plan.removedEdgeIds = [...new Set([...confirmedEdges, ...plan.removedEdgeIds])];
    }
    const unconfirmedEdges = plan.removedEdgeIds.filter((id) => !confirmedEdges.has(id));
    if (isEmptyPlan(plan)) {
      onClose();
      return;
    }
    if (unconfirmedEdges.length > 0) {
      const targets = unconfirmedEdges
        .map((id) => edges.find((e) => e.id === id)?.target)
        .map((id) => nodes.find((n) => n.id === id)?.data.label as string | undefined)
        .filter((label): label is string => !!label);
      setBusy(true);
      const ok = await confirm({
        title: rawT('NODE_PANEL.REWIRE.CONFIRM_TITLE', {
          count: unconfirmedEdges.length,
          step: targets[0] ?? '',
        }),
        message: rawT('NODE_PANEL.REWIRE.CONFIRM_MESSAGE', { steps: targets.join(', ') }),
        confirmLabel: rawT('NODE_PANEL.REWIRE.CONFIRM'),
        tone: 'danger',
      });
      setBusy(false);
      if (!ok) return;
    }
    applyPanelCommit(plan);
    onClose();
  };

  const pinnable = pinnableFields(shownParameters);
  const pinCount = pinnable.filter((p) => isFaceField(p, draft.pins)).length;
  const changedCount = changedFromDefault(draft.params, shownParameters).length;
  const missingCount = [...tiers.placements.values()].filter(
    (p) => p.kind === 'required' && !p.satisfied
  ).length;
  const hasError =
    (showErrors && problems.length > 0) ||
    shownParameters.some((p) => findingsFor(p.name).some((f) => f.severity === 'error'));
  const outputs = shownText.connections?.outputs ?? [];
  const defaults = parameterDefaults(shownParameters);
  const ownEdges = edges
    .filter((e) => e.source === instanceId)
    .map((e) => ({
      id: e.id,
      sourceHandle: e.sourceHandle,
      targetLabel: (nodes.find((n) => n.id === e.target)?.data.label as string) ?? e.target,
    }));
  const rewire = rewireNotes(outputs, state.baseline.params, draft.params, defaults, ownEdges);
  const rewireSteps = [...new Set(rewire.flatMap((note) => note.steps))];
  const hasInputs = edges.some((e) => e.target === instanceId);
  const hasFailurePort = outputs.some(
    (o) => o.name === 'failure' || (o.kinds ?? []).includes('error')
  );
  const failure: FailureState = !hasFailurePort
    ? 'no_port'
    : ownEdges.some((e) => e.sourceHandle === 'failure')
      ? 'choose'
      : 'not_linked';
  const isTrigger = shown.category === 'triggers' || shown.category === 'trigger';
  // Parameters that decide whether the step fails, while they apply (decision 18).
  const failureParameters = shownParameters
    .filter((p) => p.decidesFailure && p.type === 'boolean')
    .filter((p) => {
      const kind = tiers.placements.get(p.name)?.kind;
      return kind === 'required' || kind === 'optional';
    })
    .map((p) => {
      const value = draft.params[p.name] ?? p.default;
      return {
        name: p.name,
        label: t(p.label),
        sentence: t(value ? p.decidesFailure!.whenTrue : p.decidesFailure!.whenFalse),
      };
    });
  const renameCount = countReferences(state.baseline.step.alias, graphNodes, instanceId);
  const settingsChanged = changedStepSettings(draft.step).length;
  const settingsWords = [
    settingsChanged ? rawT('NODE_PANEL.TABS.CHANGED', { count: settingsChanged }) : null,
    showErrors && stepProblems.length ? rawT('NODE_PANEL.TABS.HAS_ERROR') : null,
  ].filter(Boolean);
  const update = getNodeUpdate(data.nodeId, data.version);
  const updateAvailable = update?.state === 'update_available';
  const summary = shownText.summary
    ? t(shownText.summary)
    : firstSentence(t(shownText.description ?? ''));

  const parameterWords = [
    changedCount ? rawT('NODE_PANEL.TABS.CHANGED', { count: changedCount }) : null,
    missingCount ? rawT('NODE_PANEL.TABS.REQUIRED_NOT_SET', { count: missingCount }) : null,
    hasError ? rawT('NODE_PANEL.TABS.HAS_ERROR') : null,
  ].filter(Boolean);

  const applyPreset = (configuration: Record<string, unknown>, provenance: unknown) =>
    dispatch({
      type: 'applyPreset',
      configuration,
      partial: true,
      provenance: provenance as never,
    });

  return (
    <>
      <NodePanelHeader
        titleId={titleId}
        stepName={draft.step.label}
        nodeTitle={shown.title}
        nodeTitleLabel={shownText.title}
        icon={shownText.icon}
        version={draft.version}
        summary={summary}
        pinCount={pinCount}
        hasPinOverrides={Object.keys(draft.pins).length > 0}
        onResetPins={() => dispatch({ type: 'resetPins' })}
        onSaveAsPreset={() => setSaveAsOpen(true)}
        onResetDefaults={() => dispatch({ type: 'resetNodeDefaults' })}
        onClose={() => void handleClose()}
        updateAvailable={updateAvailable}
        onOpenChangeLog={() => {
          setTab('docs');
          setDocsView('changelog');
        }}
        isBusy={busy}
        preset={
          <>
            <PresetPicker
              nodeId={data.nodeId}
              nodeVersion={draft.version}
              currentValues={draft.params}
              initialPresetId={draft.preset?.sourcePresetId}
              onApply={applyPreset}
              compact
            />
            <PresetProvenanceChip
              nodeId={data.nodeId}
              provenance={draft.preset}
              currentValues={draft.params}
              isImported={isImported}
              onApplyUpdate={applyPreset}
              onSaveAsPreset={() => setSaveAsOpen(true)}
            />
          </>
        }
      />

      <Tabs
        selectedKey={tab}
        onSelectionChange={(key: Key) => setTab(key as PanelTab)}
        className="flex min-h-0 flex-1 flex-col"
      >
        <div className="px-4 pt-2">
          <TabList variant="folder" aria-label={rawT('NODE_PANEL.TABS.LABEL')}>
            <Tab
              id="parameters"
              icon={<SlidersHorizontal className="h-3.5 w-3.5" aria-hidden="true" />}
              indicator={
                parameterWords.length ? (
                  // A bare number beside the tab read as nothing in particular (UI
                  // review): it says "2 changed", and the full state is in
                  // the title and for screen readers.
                  <span
                    className="text-[11px] font-normal tabular-nums text-[var(--color-text-secondary)]"
                    title={parameterWords.join(', ')}
                  >
                    <span aria-hidden="true">
                      {hasError ? '● ' : missingCount ? '○ ' : ''}
                      {changedCount ? rawT('NODE_PANEL.TABS.CHANGED', { count: changedCount }) : ''}
                    </span>
                    <span className="sr-only">, {parameterWords.join(', ')}</span>
                  </span>
                ) : undefined
              }
            >
              {rawT('NODE_PANEL.TABS.PARAMETERS')}
            </Tab>
            <Tab
              id="settings"
              icon={<Timer className="h-3.5 w-3.5" aria-hidden="true" />}
              indicator={
                settingsWords.length ? (
                  <span
                    className="text-[11px] font-normal tabular-nums text-[var(--color-text-secondary)]"
                    title={settingsWords.join(', ')}
                  >
                    <span aria-hidden="true">
                      {showErrors && stepProblems.length ? '● ' : ''}
                      {settingsChanged
                        ? rawT('NODE_PANEL.TABS.CHANGED', { count: settingsChanged })
                        : ''}
                    </span>
                    <span className="sr-only">, {settingsWords.join(', ')}</span>
                  </span>
                ) : undefined
              }
            >
              {rawT('NODE_PANEL.TABS.SETTINGS')}
            </Tab>
            <Tab
              id="docs"
              icon={<BookOpen className="h-3.5 w-3.5" aria-hidden="true" />}
              indicator={
                updateAvailable ? (
                  <span className="text-xs">
                    <span
                      aria-hidden="true"
                      className="inline-block h-1.5 w-1.5 rounded-full bg-[var(--color-primary)]"
                    />
                    <span className="sr-only">, {rawT('NODE_PANEL.TABS.UPDATE')}</span>
                  </span>
                ) : undefined
              }
            >
              {rawT('NODE_PANEL.TABS.DOCS')}
            </Tab>
          </TabList>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto bg-[var(--field-group-card)] px-4 py-3 [scroll-padding-block:8px]">
          <TabPanel id="parameters">
            {shownParameters.length === 0 ? (
              <p className="py-8 text-center text-sm text-[var(--color-text-secondary)]">
                {rawT('NODE_PANEL.NO_PARAMETERS')}
              </p>
            ) : (
              <ParameterForm
                parameters={shownParameters}
                sections={shownText.sections}
                values={draft.params}
                pins={draft.pins}
                onChange={(name, value) => {
                  dispatch({ type: 'setParam', name, value });
                  clearServerIssue(instanceId, name);
                }}
                onUseDefault={(name) => dispatch({ type: 'useDefault', name })}
                onTogglePin={(name) => dispatch({ type: 'togglePin', name })}
                errors={errors}
                findingsFor={findingsFor}
                context={{
                  ownInstanceId: instanceId,
                  ownNodeType: data.nodeId,
                  upstream,
                  suppliedVariables: shown.suppliedVariables?.map((v) => v.name),
                  stepLabel,
                }}
                expanded={expanded}
                onExpandedChange={setExpanded}
                registerControl={(name, handle) => {
                  if (handle) controls.current.set(name, handle);
                  else controls.current.delete(name);
                }}
                focusParameter={focusParameter}
                tiers={tiers}
                disabled={busy}
                rewire={rewire}
                baseline={state.baseline.params}
                factValue={(name) =>
                  inertLabel && name === 'label'
                    ? draft.step.label
                    : capability.facts.get(name)?.value
                }
                onSeeOutputs={() => {
                  setTab('docs');
                  setDocsView('outputs');
                }}
              />
            )}
            {/* The webhook trigger's own inbound endpoint: not a node parameter, so it
                is read-only here and never travels with clones or exports. */}
            {data.nodeId === 'webhook-trigger' && (
              <FieldBox
                className="mt-3"
                label={
                  <span className="text-sm font-medium text-[var(--color-text)]">
                    {rawT('NODE_PANEL.GROUP.ENDPOINT')}
                  </span>
                }
              >
                <WebhookTriggerSection pipelineId={pipelineId} instanceId={instanceId} />
              </FieldBox>
            )}
          </TabPanel>
          <TabPanel id="settings">
            <SettingsTab
              step={draft.step}
              onStepChange={(patch) => {
                dispatch({ type: 'setStep', patch });
                for (const key of Object.keys(patch))
                  clearServerIssue(instanceId, stepWireField(key));
              }}
              baselineAlias={state.baseline.step.alias}
              renameCount={renameCount}
              hasInputs={hasInputs}
              failure={failure}
              failureParameters={failureParameters}
              onGoToParameter={focusParameter}
              isTrigger={isTrigger}
              facts={{
                maxRetries: shown.maxRetries,
                pipelineRetries,
                compute: shown.compute,
                // EventBridge steps compile no retrier of their own.
                noRetrier: shown.executionPattern === 'eventbridge',
              }}
              errors={stepErrors}
              expanded={settingsExpanded}
              onExpandedChange={setSettingsExpanded}
              stateDeclaration={shown.state}
              registerControl={(key, handle) => {
                if (handle) controls.current.set(key, handle);
                else controls.current.delete(key);
              }}
              disabled={busy}
            />
          </TabPanel>
          <TabPanel id="docs">
            <DocsTab
              view={docsView}
              onViewChange={setDocsView}
              readmeMarkdown={shownText.readmeMarkdown}
              nodeId={data.nodeId}
              currentVersion={state.baseline.version}
              stagedVersion={staged?.target.version}
              isBusy={busy}
              onUpdate={async (version) => {
                setBusy(true);
                const confirmed = await confirmUpdate(data.nodeId, version);
                setBusy(false);
                if (!confirmed) return;
                dispatch({
                  type: 'stageVersion',
                  version,
                  parameters: formParameters(nodeVersionParameters(confirmed.target)),
                });
                setStaged(confirmed);
              }}
              hasUpdate={updateAvailable}
              outputs={{
                outputs,
                parameters: shownParameters,
                values: draft.params,
                defaults,
                alias: draft.step.alias,
                linkedTo: (port) =>
                  edges
                    .filter((e) => e.source === instanceId && e.sourceHandle === port)
                    .map((e) => nodes.find((n) => n.id === e.target)?.data.label as string)
                    .filter(Boolean),
                onChangeField: focusParameter,
              }}
            />
          </TabPanel>
        </div>
      </Tabs>

      {/* Port changes are announced outside the panel body, politely. */}
      <div aria-live="polite" className="sr-only">
        {rewireSteps.length
          ? rawT('NODE_PANEL.REWIRE.ANNOUNCE', {
              count: rewireSteps.length,
              steps: rewireSteps.join(', '),
            })
          : ''}
      </div>
      <ErrorSummary problems={summaryProblems} onGoTo={focusParameter} />
      <PanelFooter
        unsaved={unsaved}
        isBusy={busy}
        onRevert={() => {
          dispatch({ type: 'revert' });
          setStaged(null);
          setShowErrors(false);
        }}
        onCancel={() => void handleClose()}
        onSave={() => void handleSave()}
      />

      <SaveAsPresetDialog
        isOpen={saveAsOpen}
        onClose={() => setSaveAsOpen(false)}
        nodeId={data.nodeId}
        nodeVersion={draft.version}
        // What is on screen, without derived values: the server recomputes those.
        configuration={Object.fromEntries(
          Object.entries(draft.params).filter(
            ([name]) => !shownParameters.find((p) => p.name === name)?.derived
          )
        )}
        defaultName={shown.title}
        onSaved={(provenance) => applyPreset({}, provenance)}
      />
    </>
  );
}
