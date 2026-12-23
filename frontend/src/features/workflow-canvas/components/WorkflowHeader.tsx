import { memo, useState } from 'react';
import {
  ArrowLeft,
  Database,
  FlaskConical,
  History,
  Rocket,
  Save,
  Undo2,
  UserCog,
  Users,
} from 'lucide-react';
import { Button, Input, Tooltip, Spinner, Dialog, Badge } from '@/shared/components/ui/primitives';
import { useNavigateBack } from '@/shared/components/navigation';
import { VersionBadge } from './VersionBadge';
import { DeploymentStatusBadge } from './DeploymentStatusBadge';
import { PipelineScopeControl } from './PipelineScopeControl';
import { PipelineRunAsControl } from './PipelineRunAsControl';
import { useAuthUser } from '@/features/auth';
import { useWorkflowMetadata, useWorkflowActions, useDeploymentStatus, useIsDirty } from '../store';
import { useI18n } from '@/i18n';
import { usePermission, useWorkflowPermissions } from '@/authorization';
import { canvasChromeClasses } from '../utils/canvasChrome';
import { isInFlightStatus } from '../hooks/useDeploymentPolling';
import { usePipelineAliases } from '@/features/pipelines/api/promotion';
import { EnvironmentChipRow } from '@/features/pipelines/components/EnvironmentChip';
import { PromotionDiffModal } from '@/features/pipelines/components/PromotionDiffModal';
import type { EnvironmentAlias } from '@/features/pipelines/types';
// Version currency: the same shared component and the
// same bulk endpoint the pipelines list uses — never a second implementation.
import {
  useTemplateUpdateAvailability,
  updateAvailabilityKeyOf,
} from '@/features/templates/api/updateAvailability';
import { UpdateAvailableChip } from '@/features/templates/components/TemplateUpdateAvailabilityChip';
import { NodeUpdatesChip } from '@/features/pipelines/components/NodeUpdatesChip';
import { useNodeUpdateAvailabilityContext } from '../context/nodeUpdateAvailabilityContext';

interface WorkflowHeaderProps {
  /** Pipeline ID for an existing pipeline; undefined for a new, unsaved one. */
  pipelineId?: string;
  onVersionHistoryClick?: () => void;
  /** Open the pipeline's execution-history dock (canvas Visual Replay entry, F6). */
  onRunsClick?: () => void;
  /** Open the pipeline state dialog (settings and the read-only state browser). */
  onStateClick?: () => void;
  /** Open the draft-test dialog (Test While You Build). */
  onTestClick?: () => void;
  onDeployClick?: () => void;
  onSaveClick?: () => void;
  /** Discard unsaved edits, reverting to the last persisted config. */
  onDiscardClick?: () => void;
  isSaving?: boolean;
}

/**
 * Top-left floating header — Back • Name • Version • Deployment • Save • Deploy.
 *
 * The deployment badge reflects the real backend deployment status (kept in
 * sync by `useDeploymentPolling`), so there is no separate mock "workflow
 * status" indicator. Single-row glass pill positioned with
 * `left: var(--wf-nav-offset)` so it clears the 70px primary nav rail.
 */
export const WorkflowHeader = memo(
  ({
    pipelineId,
    onVersionHistoryClick,
    onRunsClick,
    onStateClick,
    onTestClick,
    onDeployClick,
    onSaveClick,
    onDiscardClick,
    isSaving,
  }: WorkflowHeaderProps) => {
    const { t } = useI18n(['workflows', 'common']);
    const metadata = useWorkflowMetadata();
    const deploymentStatus = useDeploymentStatus(pipelineId ?? '');
    const { setWorkflowName, setWorkflowTeamId, setWorkflowRunAs } = useWorkflowActions();
    // Run-as: who the pipeline's collection steps act as when nobody started
    // the run. Edited in its own small dialog; persisted with the next Save.
    const [isRunAsDialogOpen, setIsRunAsDialogOpen] = useState(false);
    const openRunAsDialog = () => setIsRunAsDialogOpen(true);
    const currentUser = useAuthUser();
    // Team scope: edited in a small dialog off the header
    // pill (the least invasive metadata surface — the header already owns the
    // pipeline name). Persisted with the next Save/Deploy.
    const [isScopeDialogOpen, setIsScopeDialogOpen] = useState(false);
    const { canUpdate, canExecute } = useWorkflowPermissions();
    const { currentVersion } = metadata;

    // Environment truth: env→version chips on the canvas
    // header, from the same server-computed truth as the pipeline list. Live
    // refresh on promotion comes from query invalidation in usePromoteAlias.
    const { data: aliasData } = usePipelineAliases(pipelineId);

    // Template version currency: the detail surface asks
    // the same bulk endpoint about this one pipeline. The chip carries the
    // click-through to the source entry's catalog detail.
    const currencyRef = pipelineId
      ? { destination: 'pipelines', runtimeResourceId: pipelineId }
      : null;
    const { data: currencyByRef } = useTemplateUpdateAvailability(currencyRef ? [currencyRef] : []);
    const currencyItem = currencyRef
      ? currencyByRef?.[updateAvailabilityKeyOf(currencyRef)]
      : undefined;
    // Aggregate node-version updates for the whole graph (from the canvas-level
    // provider, already Q4-gated): the header roll-up next to the template chip.
    const { outdatedCount: nodeUpdatesCount } = useNodeUpdateAvailabilityContext();
    const [promotionTarget, setPromotionTarget] = useState<EnvironmentAlias | null>(null);
    // Affordance-only mirror: the chip opens the promote flow only
    // when the caller may manage aliases; the server decision is authoritative.
    const { can } = usePermission();
    const canPromote = can('manage', 'Workflow');

    const isDeploying = isInFlightStatus(deploymentStatus);

    // "Draft changes" signal (chosen model): the deployed version is immutable;
    // edits live in the working config until the next Deploy. Surface a badge
    // when the canvas has unsaved/undeployed edits so the user knows "what's on
    // screen ≠ what's running". Uses the store's dirty flag (a client-consistent
    // snapshot diff since load) rather than the manifest hash-diff, which can't
    // work: the client hashes FNV-1a while the backend manifest is SHA-256, so
    // the two never compare equal. Only meaningful for a saved pipeline.
    const isDirty = useIsDirty();
    // The three save states: unsaved edits (Draft), saved but not deployed
    // ("Version N · not deployed"), and deployed and current (the deployed badge).
    const deployed = currentVersion.deployedVersion;
    const savedNotDeployed =
      !!pipelineId && (typeof deployed !== 'number' || currentVersion.version > deployed);
    const versionChip: {
      label: string;
      variant?: 'success' | 'default';
      state?: string;
      hint?: string;
    } = !pipelineId
      ? { label: currentVersion.versionLabel }
      : savedNotDeployed
        ? {
            label: t('CANVAS.VERSION_CHIP_NOT_DEPLOYED', { version: currentVersion.version }),
            variant: 'default',
            state: 'not-deployed',
            hint:
              typeof deployed === 'number'
                ? t('NODE_PANEL.CANVAS.VERSION_NOT_DEPLOYED_HINT', {
                    version: currentVersion.version,
                    running: deployed,
                  })
                : t('NODE_PANEL.CANVAS.VERSION_NOT_DEPLOYED_HINT_NEVER', {
                    version: currentVersion.version,
                  }),
          }
        : currentVersion.version === deployed
          ? {
              label: t('CANVAS.VERSION_CHIP_DEPLOYED', { version: currentVersion.version }),
              variant: 'success',
              state: 'deployed',
              hint: t('CANVAS.DEPLOYED_VERSION_HINT', { version: deployed }),
            }
          : { label: t('CANVAS.VERSION_CHIP', { version: currentVersion.version }) };

    // The canvas opens from the pipeline list, an execution, the runs dock and a replay;
    // Back returns to whichever it was. A cold open falls back to the pipeline list.
    const handleBack = useNavigateBack({ to: '/workflows/pipelines' });

    return (
      <div
        className={canvasChromeClasses({
          padding: 'sm',
          // `min-w-0` lets the name field truncate inside the flex row; the
          // `max-w` guard reserves the right edge for the node palette so the
          // toolbar never grows underneath it. The palette is collapsible and
          // opens at 256px (+1rem inset ≈ 288px); we reserve that so normal
          // viewports keep full toolbar room. If a user drags the palette wider
          // AND is on a narrow screen, the name field (shrink-0, but with a
          // full-name tooltip) is the graceful fallback rather than the toolbar
          // sliding under the palette.
          className:
            'absolute top-4 z-10 flex items-center gap-2 min-w-0 ' +
            'max-w-[calc(100vw-var(--wf-nav-offset)-288px)]',
        })}
        style={{ left: 'var(--wf-nav-offset)' }}
        data-onboarding="canvas-header"
      >
        <Tooltip content={t('ACCESSIBILITY.GO_BACK')}>
          <Button
            size="sm"
            variant="ghost"
            onPress={handleBack}
            aria-label={t('ACCESSIBILITY.GO_BACK')}
          >
            <ArrowLeft className="w-4 h-4" />
          </Button>
        </Tooltip>

        {canUpdate ? (
          <Tooltip content={metadata.name}>
            <Input
              value={metadata.name}
              onChange={setWorkflowName}
              // Size to the name length so it isn't cut off, clamped between a
              // comfortable floor and a cap that (with the header's max-width
              // guard below) keeps the toolbar clear of the right-side node
              // palette. Driven by an explicit ch width rather than CSS
              // `field-sizing` so it works in every browser; `min`/`max` bound
              // it and the tooltip covers the rare capped/truncated name.
              className="h-8 shrink-0 text-sm font-medium"
              style={{
                width: `clamp(10rem, ${Math.max(metadata.name.length, 6) + 3}ch, 24rem)`,
              }}
              aria-label={t('CANVAS.WORKFLOW_NAME')}
            />
          </Tooltip>
        ) : (
          <Tooltip content={metadata.name}>
            <span className="text-sm font-medium text-text truncate max-w-[24rem]">
              {metadata.name}
            </span>
          </Tooltip>
        )}

        {/* Team scope: badge for team-scoped pipelines;
            pressing it (when editable) opens the scope dialog. Tenant-scoped
            pipelines show only a subtle icon button to set a team scope. */}
        {canUpdate ? (
          <Tooltip content={t('PIPELINES.SCOPE.LABEL')}>
            <Button
              size="sm"
              variant="ghost"
              onPress={() => setIsScopeDialogOpen(true)}
              aria-label={t('PIPELINES.SCOPE.LABEL')}
            >
              <Users className="w-4 h-4" />
              {metadata.teamId && <Badge variant="primary">{t('PIPELINES.SCOPE.TEAM')}</Badge>}
            </Button>
          </Tooltip>
        ) : (
          metadata.teamId && (
            <Badge variant="primary">
              <Users className="w-3 h-3 mr-1" />
              {t('PIPELINES.SCOPE.TEAM')}
            </Badge>
          )
        )}

        {/* Run-as: only for a saved pipeline (the create call takes none), and
            only where the caller may edit. A badge shows when one is set. */}
        {pipelineId &&
          (canUpdate ? (
            <Tooltip content={t('PIPELINES.RUN_AS.LABEL')}>
              <Button
                size="sm"
                variant="ghost"
                onPress={openRunAsDialog}
                aria-label={t('PIPELINES.RUN_AS.LABEL')}
              >
                <UserCog className="w-4 h-4" />
                {metadata.runAs && <Badge variant="primary">{t('PIPELINES.RUN_AS.BADGE')}</Badge>}
              </Button>
            </Tooltip>
          ) : (
            metadata.runAs && (
              <Badge variant="primary">
                <UserCog className="w-3 h-3 mr-1" />
                {t('PIPELINES.RUN_AS.BADGE')}
              </Badge>
            )
          ))}

        <div className="h-5 w-px bg-[var(--surface-border)]" aria-hidden="true" />

        {/* One version chip: the version on screen and, when it
            is saved, whether it is the one running — "v4 · Deployed" or "v5 · Not
            deployed". A separate "Deployed v4" beside "V4" said the same thing twice.
            When an older version is open, the running one keeps its own badge. */}
        <Tooltip
          content={versionChip.hint ?? t('CANVAS.NODE_VERSION_PICKER', { title: metadata.name })}
        >
          <button
            type="button"
            onClick={onVersionHistoryClick}
            className="hover:opacity-80 transition-opacity"
            aria-label={t('CANVAS.NODE_VERSION_PICKER', { title: metadata.name })}
          >
            {versionChip.variant ? (
              <Badge
                variant={versionChip.variant}
                className="text-xs font-semibold"
                data-header-state={versionChip.state}
              >
                {versionChip.label}
              </Badge>
            ) : (
              <VersionBadge version={versionChip.label} />
            )}
          </button>
        </Tooltip>

        {/* Deployment status badge. When the pipeline is DEPLOYED we suppress
            this standalone "Deployed" pill because the deployed-version badge
            below ("Deployed v1") already conveys both the status and which
            version is live — rendering both was redundant (two green
            "Deployed" pills). For every non-deployed state (Draft, in-flight
            provisioning, Failed, …) there is no version badge to fold it into,
            so the status badge is shown. */}
        {!(
          deploymentStatus === 'DEPLOYED' && typeof currentVersion.deployedVersion === 'number'
        ) && <DeploymentStatusBadge status={deploymentStatus} />}

        {/* A newer source-template version is visible.
            The chip links to the entry's catalog detail; it offers no update
            control — acting on a newer version is a fresh import (AR31). */}
        <UpdateAvailableChip surface="detail" item={currencyItem} />
        {/* Aggregate node-version updates for this graph (update-availability
            standardization): a count roll-up beside the template chip. */}
        <NodeUpdatesChip count={nodeUpdatesCount} />

        {/* An older version is open: the running one, named on its own. */}
        {pipelineId &&
          typeof deployed === 'number' &&
          !savedNotDeployed &&
          currentVersion.version !== deployed && (
            <Tooltip content={t('CANVAS.DEPLOYED_VERSION_HINT', { version: deployed })}>
              <Badge variant="success">{t('CANVAS.DEPLOYED_VERSION', { version: deployed })}</Badge>
            </Tooltip>
          )}

        {isDirty && (
          <Tooltip
            content={
              pipelineId
                ? t('NODE_PANEL.CANVAS.DRAFT_HINT', { next: currentVersion.version + 1 })
                : t('NODE_PANEL.CANVAS.DRAFT_HINT_NEW')
            }
          >
            <Badge variant="warning" data-header-state="draft">
              {t('NODE_PANEL.CANVAS.DRAFT')}
            </Badge>
          </Tooltip>
        )}

        {/* Environment truth: env swatch • alias • served
            version, with the "N behind" nudge. Pressing a chip opens the
            guarded promote flow when permitted. */}
        {aliasData && aliasData.aliases.length > 0 && (
          <>
            <div className="h-5 w-px bg-[var(--surface-border)]" aria-hidden="true" />
            <EnvironmentChipRow
              aliases={aliasData.aliases}
              compact
              onChipPress={canPromote ? (alias) => setPromotionTarget(alias) : undefined}
            />
          </>
        )}

        {/* Runs dock — pipeline execution history → canvas replay. Only for
            a saved pipeline (a new/unsaved canvas has no runs yet). */}
        {pipelineId && onRunsClick && (
          <>
            <div className="h-5 w-px bg-[var(--surface-border)]" aria-hidden="true" />
            {/* Runs, State, Discard and Run test show only their icon below 2xl (each
                keeps its tooltip and accessible name). With every label the toolbar
                outgrew its max width, and Deploy spilled onto the node palette. */}
            <Tooltip content={t('CANVAS.RUNS_DOCK.OPEN')}>
              <Button
                size="sm"
                variant="ghost"
                onPress={onRunsClick}
                aria-label={t('CANVAS.RUNS_DOCK.OPEN')}
              >
                <History className="w-4 h-4" />
                <span className="hidden 2xl:inline">{t('CANVAS.RUNS_DOCK.OPEN')}</span>
              </Button>
            </Tooltip>
          </>
        )}

        {/* Pipeline state: settings and the
            read-only browser. Only for a saved pipeline — state belongs to a
            pipeline row. */}
        {pipelineId && onStateClick && (
          <Tooltip content={t('STATE.DIALOG_TITLE')}>
            <Button
              size="sm"
              variant="ghost"
              onPress={onStateClick}
              aria-label={t('STATE.DIALOG_TITLE')}
              data-testid="canvas-state-button"
            >
              <Database className="w-4 h-4" />
              <span className="hidden 2xl:inline">{t('STATE.OPEN')}</span>
            </Button>
          </Tooltip>
        )}

        {/* Discard — revert the canvas to the last persisted config. Shown only
            when there are unsaved/undeployed edits to throw away. */}
        {canUpdate && onDiscardClick && !!pipelineId && isDirty && (
          <>
            <div className="h-5 w-px bg-[var(--surface-border)]" aria-hidden="true" />
            <Tooltip content={t('CANVAS.DISCARD_HINT')}>
              <Button
                size="sm"
                variant="ghost"
                onPress={onDiscardClick}
                aria-label={t('CANVAS.DISCARD')}
              >
                <Undo2 className="w-3.5 h-3.5" />
                <span className="hidden 2xl:inline">{t('CANVAS.DISCARD')}</span>
              </Button>
            </Tooltip>
          </>
        )}

        {canUpdate && (
          <>
            <div className="h-5 w-px bg-[var(--surface-border)]" aria-hidden="true" />
            <Button
              size="sm"
              variant="default"
              onPress={onSaveClick}
              isDisabled={isSaving}
              data-onboarding="canvas-save"
            >
              {isSaving ? <Spinner size="sm" /> : <Save className="w-3.5 h-3.5" />}
              {t('ACTIONS.SAVE')}
            </Button>
          </>
        )}

        {/* Draft test: snapshot the canvas → ephemeral test run.
            Only for a saved pipeline — the draft route needs a pipeline row. */}
        {pipelineId && canExecute && onTestClick && (
          <>
            <div className="h-5 w-px bg-[var(--surface-border)]" aria-hidden="true" />
            <Tooltip content={t('TEST.DIALOG_TITLE')}>
              <Button
                size="sm"
                variant="default"
                onPress={onTestClick}
                aria-label={t('TEST.DIALOG_TITLE')}
                data-testid="canvas-test-button"
                data-onboarding="canvas-test"
              >
                <FlaskConical className="w-3.5 h-3.5" />
                <span className="hidden 2xl:inline">{t('TEST.SUBMIT')}</span>
              </Button>
            </Tooltip>
          </>
        )}

        {canExecute && (
          <>
            <div className="h-5 w-px bg-[var(--surface-border)]" aria-hidden="true" />
            <Button
              size="sm"
              variant="primary"
              onPress={onDeployClick}
              isDisabled={isDeploying}
              data-onboarding="canvas-deploy"
            >
              <Rocket className="w-3.5 h-3.5" />
              {t('ACTIONS.DEPLOY')}
            </Button>
          </>
        )}

        {/* Team scope dialog. Applies to the canvas store
            immediately; the scope persists with the next Save/Deploy where the
            backend enforces team membership (400 PIPE_TEAM_001/002). */}
        <Dialog isOpen={isScopeDialogOpen} onClose={() => setIsScopeDialogOpen(false)} size="sm">
          <h2 className="text-lg font-semibold text-text mb-4">{t('PIPELINES.SCOPE.LABEL')}</h2>
          <PipelineScopeControl
            teamId={metadata.teamId}
            onChange={(teamId) => setWorkflowTeamId(teamId)}
          />
          <div className="flex justify-end pt-4">
            <Button variant="primary" onPress={() => setIsScopeDialogOpen(false)}>
              {t('common:ACTIONS.CLOSE')}
            </Button>
          </div>
        </Dialog>

        {/* Run-as dialog. Applies to the canvas store immediately and persists
            with the next Save, where the server decides who may set it
            (403 PIPE_RUN_AS_DENIED). */}
        <Dialog
          isOpen={isRunAsDialogOpen}
          onClose={() => setIsRunAsDialogOpen(false)}
          size="sm"
          aria-label={t('PIPELINES.RUN_AS.LABEL')}
        >
          <h2 className="text-lg font-semibold text-text mb-4">{t('PIPELINES.RUN_AS.LABEL')}</h2>
          <PipelineRunAsControl
            runAs={metadata.runAs}
            currentUserId={currentUser?.id}
            onChange={(runAs) => setWorkflowRunAs(runAs)}
          />
          <div className="flex justify-end pt-4">
            <Button variant="primary" onPress={() => setIsRunAsDialogOpen(false)}>
              {t('common:ACTIONS.CLOSE')}
            </Button>
          </div>
        </Dialog>

        {/* Guarded promote flow — canvas entry point */}
        {pipelineId && promotionTarget && (
          <PromotionDiffModal
            isOpen={!!promotionTarget}
            onClose={() => setPromotionTarget(null)}
            pipelineId={pipelineId}
            targetAlias={promotionTarget}
          />
        )}
      </div>
    );
  }
);

WorkflowHeader.displayName = 'WorkflowHeader';

export default WorkflowHeader;
