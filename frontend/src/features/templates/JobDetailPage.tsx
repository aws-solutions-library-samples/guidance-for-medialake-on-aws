/**
 * One import job, watched to completion.
 *
 * The page renders exactly what the server sent. It holds no transition table, no
 * eligibility predicate and no counts of its own — a second implementation of
 * any of those fails silently, by withholding an action or reporting a number that
 * disagrees with the one enforcement uses.
 *
 * Three presentation rules from the UX spine that are easy to get wrong:
 *
 * - **Progress is a count fraction, never a time estimate.** A destination call has no
 *   predictable duration, so an estimate would be invented and then wrong.
 * - **The pill shows the literal state name the API returned**, in mono at job level,
 *   followed by one plain consequence sentence. The colour is the fast read; the text
 *   is the precise one.
 * - **A terminal job simply lacks the actions it cannot take.** Nothing is rendered
 *   disabled, so there is no disabled state for a user to reason about.
 */
import { Link, useNavigate } from '@tanstack/react-router';
import { useEffect, useMemo, useRef, useState } from 'react';

import { surfaceClasses } from '@/config/surface';
import { useI18n } from '@/i18n';
import { toKeySegment } from '@/i18n/keySegment';
import { Breadcrumbs, Button, Spinner } from '@/shared/components/ui/primitives';
import { formatDateTime } from '@/shared/utils';
import { logger } from '@/utils/logger';

import { useEntryDetail, type EntryPlane } from './api';
import { useImportJob, useJobAction, useJobAnnouncement, useSubmitBindings } from './api/jobs';
import { usePreviewUpdate, useResolveConflicts, useSubmitUpdate } from './api/updates';
import { progressFor } from './config/jobProgress';
import { BindingResolutionPanel } from './components/BindingResolutionPanel';
import { RollbackConfirmDialog } from './components/RollbackConfirmDialog';
import { JobModelsPanel } from './components/JobModelsPanel';
import { JobResourceTable } from './components/JobResourceTable';
import { JobStatusPill } from './components/JobStatusPill';
import { UpdatePanel } from './components/UpdatePanel';
import type { JobActionName, UpdateChoice, UpdatePlan } from './types';

export interface JobDetailPageProps {
  jobId: string;
}

export function JobDetailPage({ jobId }: JobDetailPageProps) {
  const { t, currentLanguage } = useI18n();
  const navigate = useNavigate();
  const { data: job, isPending, isError } = useImportJob(jobId);
  const action = useJobAction(jobId);
  const submitBindings = useSubmitBindings(jobId);
  const announcement = useJobAnnouncement(job);
  const headingRef = useRef<HTMLHeadingElement>(null);
  const [confirmingRollback, setConfirmingRollback] = useState(false);
  // An upgrade is addressed to the installation this job belongs to, read off the
  // frozen plan's entry — not to the job, which may not be the one that created a
  // shared resource and will eventually expire.
  const upgradeEntry = (job?.plan as { entry?: { plane?: string; entryId?: string } } | undefined)
    ?.entry;
  const upgradeAddress = {
    plane: upgradeEntry?.plane ?? '',
    entryId: upgradeEntry?.entryId ?? '',
  };
  const previewUpdate = usePreviewUpdate(upgradeAddress);
  const submitUpdate = useSubmitUpdate(upgradeAddress);
  const resolveConflicts = useResolveConflicts(jobId);
  // Held in the page rather than read from the mutation's own cache, because the plan a
  // person is reading must not be replaced by a later preview they did not ask for. A
  // diff that changed under the reader is a diff nobody agreed to.
  const [updatePlan, setUpdatePlan] = useState<UpdatePlan | null>(null);

  // Which vocabulary this job's rows belong to. Read once, used everywhere a surface
  // would otherwise assume "import": the heading, the breadcrumb, the progress fraction
  // and the resource table's plan half all differ.
  // An uninstall writes the same update axis, so it reads the same way.
  const isUpdate = job?.kind === 'update' || job?.kind === 'uninstall';
  // ...but it is not an update, and its page must not say it is one: the heading, the
  // version line and the consequence sentence are uninstall's own.
  const isUninstall = job?.kind === 'uninstall';
  const progress = job ? progressFor(job) : null;

  /**
   * One live-region string from an announcement's keys.
   *
   * The terminal announcement carries the literal state (matching the pill) plus the
   * localized consequence sentence, so a screen-reader user hears both what a sighted
   * user reads and what it means.
   */
  const announceText = (a: NonNullable<typeof announcement>) =>
    [t(a.key, a.params), a.detailKey ? t(a.detailKey) : ''].filter(Boolean).join('. ');

  /**
   * The plan half the resource table joins against.
   *
   * An update job carries the **source import's** plan verbatim in `job.plan` — it has
   * to, since the base reconstruction needs those variables — and joining rows against
   * it silently loses every plan column the moment the update adds a resource, because
   * an added logical id was never in the source plan. So an update projects its own
   * frozen plan onto the same row shape, with `toVersion` as the resolved version: the
   * table's question is "what was this row promised", and for an update the answer is
   * the target, not the version it came from.
   */
  const tablePlan = useMemo(() => {
    if (!job) return undefined;
    const updateRows = job.update?.plan?.resources;
    if (isUpdate && updateRows?.length) {
      return updateRows.map((row) => ({
        resourceLogicalId: row.resourceLogicalId,
        kind: row.kind,
        destination: row.destination,
        sourceResourceId: row.sourceResourceId,
        resolvedVersion: row.toVersion,
        level: row.level,
        dependsOn: row.dependsOn,
        variant: row.variant,
      }));
    }
    return job.plan.resources;
  }, [job, isUpdate]);

  // What this job imported, from the frozen plan. The plan is the one
  // document that always carries the entry ref, whatever state the job is in.
  const planEntry = (
    job?.plan as { entry?: { plane?: string; entryId?: string; version?: string } } | undefined
  )?.entry;
  const entryPlane: EntryPlane | null =
    planEntry?.plane === 'package' || planEntry?.plane === 'resource' ? planEntry.plane : null;
  // Friendly name first (UX checklist): one detail read, only when the plane is
  // one this tenant can address. Failure is fine — the mono ref still renders.
  const entryDetail = useEntryDetail(entryPlane ?? 'package', planEntry?.entryId ?? '', {
    enabled: Boolean(entryPlane && planEntry?.entryId),
  });

  // Keyed on the job id, not on mount: navigating between two jobs reuses this
  // component, and a mount-keyed effect would move focus on the first arrival and
  // never again.
  useEffect(() => {
    headingRef.current?.focus();
  }, [jobId]);

  /*
    The held plan belongs to the job it was previewed for.

    Because the component is reused across navigations, a preview taken on job A survived
    a move to job B — so B's page rendered A's diff, and the submit would have sent A's
    `toVersion` to B's endpoint. The server recomputes per job so nothing of A's would be
    *applied* to B; the damage is that a user approves one diff and acts on another.

    Reset during render rather than in an effect — React's documented pattern for deriving
    state from a changed input, and the same one `useJobAnnouncement` uses. An effect would
    commit one render showing the wrong plan before clearing it.
  */
  const [planFor, setPlanFor] = useState(jobId);
  if (planFor !== jobId) {
    setPlanFor(jobId);
    setUpdatePlan(null);
  }

  const onAction = (name: JobActionName) => {
    if (name === 'rollback') {
      // The page **offers**; the dialog executes. Wiring a blast-radius action straight
      // to the API would let it fire from a single click on a page a user is scanning.
      setConfirmingRollback(true);
      return;
    }
    action.mutate(name, {
      onError: (error) => logger.error('Import action failed', { jobId, name, error }),
    });
  };

  return (
    <div className="flex flex-col gap-6 p-6">
      {/*
        One live region per politeness level, both always mounted. Mounting a region at
        the same moment its content arrives is the classic way an announcement is
        missed — the region has to exist first.
      */}
      <div aria-live="polite" className="sr-only">
        {announcement?.politeness === 'polite' ? announceText(announcement) : ''}
      </div>
      <div aria-live="assertive" className="sr-only">
        {announcement?.politeness === 'assertive' ? announceText(announcement) : ''}
      </div>

      <Breadcrumbs
        aria-label={t('templates:BREADCRUMBS.LABEL')}
        items={[
          { label: t('templates:JOB.BREADCRUMB_ROOT'), to: '/workflows/templates' },
          {
            label: t('templates:JOB.BREADCRUMB_IMPORTS'),
            to: '/workflows/templates',
            // The imports half of the page, not the catalog. Update jobs are
            // listed there too — one job list, two kinds — so the trail is the same and
            // the kind is stated in the heading instead.
            search: { view: 'imports' },
          },
          { label: jobId },
        ]}
      />

      {isPending && (
        <div className="flex items-center gap-2">
          <Spinner size="sm" />
          <span className="text-text-secondary">{t('common:STATUS.LOADING')}</span>
        </div>
      )}

      {!isPending && (isError || !job) && (
        <div role="alert">
          <h1 className="text-lg font-semibold">{t('templates:JOB.NOT_FOUND')}</h1>
          <p className="text-text-secondary mt-1">{t('templates:JOB.NOT_FOUND_BODY')}</p>
        </div>
      )}

      {job && (
        <>
          <header className="flex flex-col gap-1">
            <h1 ref={headingRef} tabIndex={-1} className="text-xl font-semibold outline-none">
              {/* An update is not an import and must not claim to be one. Until this
                  read the page said "Import" over an update job, whose rows report
                  `updated` and whose plan is a diff — three different vocabularies
                  under one heading. */}
              {isUninstall
                ? t('templates:JOB.HEADING_UNINSTALL')
                : isUpdate
                  ? t('templates:JOB.HEADING_UPDATE')
                  : t('templates:JOB.HEADING')}
            </h1>
            {/* An identifier: mono, and never in prose. */}
            <p className="text-text-secondary font-mono text-xs">{jobId}</p>
            {isUpdate && !isUninstall && job.update && (
              <p className="text-text-secondary text-sm">
                {t('templates:JOB.UPDATE_FROM_TO', {
                  from: job.update.fromVersion,
                  to: job.update.toVersion,
                })}
              </p>
            )}
            {/* What was imported — friendly name first, then the exact ref.
                Linked back to the entry when its plane is addressable. */}
            {planEntry?.entryId && (
              <p className="text-text-secondary text-sm">
                {entryDetail.data?.name && <span>{entryDetail.data.name} · </span>}
                {entryPlane ? (
                  <Link
                    to="/workflows/templates/$entryId"
                    params={{ entryId: planEntry.entryId }}
                    search={{ plane: entryPlane }}
                    className="text-accent font-mono text-xs hover:underline"
                  >
                    {planEntry.entryId}
                    {planEntry.version ? `@${planEntry.version}` : ''}
                  </Link>
                ) : (
                  <span className="font-mono text-xs">
                    {planEntry.entryId}
                    {planEntry.version ? `@${planEntry.version}` : ''}
                  </span>
                )}
              </p>
            )}
            {/* Localized to the user's locale and timezone — never raw ISO. */}
            {job.createdAt && (
              <p className="text-text-secondary text-xs">
                {t('templates:JOB.STARTED_AT', { time: formatDateTime(job.createdAt) })}
                {job.updatedAt && (
                  <span>
                    {' · '}
                    {t('templates:JOB.UPDATED_AT', { time: formatDateTime(job.updatedAt) })}
                  </span>
                )}
              </p>
            )}
          </header>

          <section className={`${surfaceClasses('card')} flex flex-col gap-3 p-4`}>
            <div className="flex flex-wrap items-center gap-3">
              <JobStatusPill state={job.state} level="job" />
              {/*
                A count fraction, never a time estimate. Both numbers come from the
                server's own derivation over the rows below — read through `progressFor`
                so an update counts the axis it actually writes. Reading `counts.created`
                here reported "0 of 8" for the entire life of every update.
              */}
              <p className="text-sm tabular-nums">
                {isUpdate
                  ? t('templates:JOB.PROGRESS_UPDATE', {
                      done: progress?.done ?? 0,
                      total: progress?.total ?? 0,
                    })
                  : t('templates:JOB.PROGRESS', {
                      created: progress?.done ?? 0,
                      total: progress?.total ?? 0,
                    })}
              </p>
              {(progress?.failed ?? 0) > 0 && (
                <p className="text-sm tabular-nums" style={{ color: 'var(--tier-danger-ink)' }}>
                  {t('templates:JOB.FAILED_COUNT', { amount: progress?.failed ?? 0 })}
                </p>
              )}
              {(progress?.awaitingDecision ?? 0) > 0 && (
                <p className="text-sm tabular-nums" style={{ color: 'var(--tier-warning-ink)' }}>
                  {t('templates:JOB.CONFLICT_COUNT', { amount: progress?.awaitingDecision ?? 0 })}
                </p>
              )}
            </div>

            {/*
              The update axis' own breakdown. `created/total` says nothing about an
              update: these six counts are the outcome, and without them a finished
              update of eight resources reports no numbers at all.
            */}
            {isUpdate && (
              <dl className="text-text-secondary flex flex-wrap gap-x-4 gap-y-1 text-xs tabular-nums">
                {(
                  [
                    ['updated', job.counts.updated],
                    ['added', job.counts.added],
                    ['unchanged', job.counts.unchanged],
                    ['skippedKeptMine', job.counts.skippedKeptMine],
                    ['orphaned', job.counts.orphaned],
                    ['conflict', job.counts.conflict],
                    // A refused row is an outcome the plan predicted and the run
                    // honoured; without it here the count strip added up to less than
                    // the total and the reader had no idea where the difference went.
                    ['refused', job.counts.refused],
                  ] as const
                )
                  .filter(([, amount]) => amount > 0)
                  .map(([name, amount]) => (
                    <div key={name} className="flex gap-1">
                      <dt>{t(`templates:JOB.UPDATE_COUNTS.${toKeySegment(name)}`)}</dt>
                      {/* `toLocaleString`, not string coercion: these are quantities,
                          and the summary strip already localizes its own. Two number
                          formats on one feature is a locale bug with a long tail. */}
                      <dd className="font-medium">{amount.toLocaleString(currentLanguage)}</dd>
                    </div>
                  ))}
              </dl>
            )}

            {/* One plain consequence sentence beneath the literal state name. */}
            <p className="text-text-secondary text-sm">
              {isUninstall
                ? t(`templates:JOB.UNINSTALL_CONSEQUENCE.${toKeySegment(job.state)}`, {
                    defaultValue: t(`templates:JOB.CONSEQUENCE.${toKeySegment(job.state)}`),
                  })
                : t(`templates:JOB.CONSEQUENCE.${toKeySegment(job.state)}`)}
            </p>

            {job.warnings.length > 0 && (
              <ul className="flex flex-col gap-1" aria-label={t('templates:JOB.WARNINGS')}>
                {job.warnings.map((warning) => (
                  <li
                    key={warning}
                    className="text-xs"
                    style={{ color: 'var(--tier-warning-ink)' }}
                  >
                    {warning}
                  </li>
                ))}
              </ul>
            )}

            {/*
              Exactly the actions the server returned. A terminal job renders none
              rather than rendering them disabled.
            */}
            {job.availableActions.length > 0 && (
              <div className="flex flex-wrap gap-2">
                {job.availableActions.map((name) => (
                  <Button
                    key={name}
                    size="sm"
                    variant={name === 'rollback' ? 'danger' : 'secondary'}
                    isDisabled={action.isPending}
                    onPress={() => onAction(name)}
                  >
                    {t(`templates:JOB.ACTION.${toKeySegment(name)}`)}
                  </Button>
                ))}
              </div>
            )}
          </section>

          {/*
            Only on a parked job. On a running or finished one the requirements are
            history, and rendering controls for decisions that can no longer be taken
            would offer an action the server will refuse.
          */}
          {job.state === 'awaiting_bindings' && (
            <BindingResolutionPanel
              requirements={job.bindingRequirements ?? []}
              isCommitting={submitBindings.isPending}
              onCommit={(answers) =>
                submitBindings.mutate(answers, {
                  onError: (error) => logger.error('Submitting bindings failed', { jobId, error }),
                })
              }
            />
          )}

          {/*
            The update path, offered only on a settled IMPORT that produced something.
            Not on an update job (updating an update would need the original import's
            variables, which an update job inherits rather than owns) and not while a
            job is moving — a reconcile against resources that are still being created
            would diff against a half-built tenant.
          */}
          {/* Not on a rolled-back import either: its resources are gone, so there is
              nothing to reconcile and the preview can only report the version it ran. */}
          {!isUpdate && job.settled && job.state !== 'rolled_back' && job.counts.total > 0 && (
            <UpdatePanel
              plan={updatePlan}
              isPreviewing={previewUpdate.isPending}
              isSubmitting={submitUpdate.isPending}
              // Surfaced in the panel, not only logged. The server's refusals are the
              // most useful sentences on this surface, and a rejected update that shows
              // nothing is indistinguishable from a click that never registered.
              error={previewUpdate.error ?? submitUpdate.error}
              onPreview={() =>
                previewUpdate.mutate(
                  {},
                  {
                    onSuccess: setUpdatePlan,
                    onError: (error) =>
                      logger.error('Previewing an update failed', { jobId, error }),
                  }
                )
              }
              onSubmit={(choices: Record<string, UpdateChoice>) => {
                if (!updatePlan) return;
                submitUpdate.mutate(
                  { toVersion: updatePlan.toVersion, choices },
                  {
                    onSuccess: (created) => {
                      setUpdatePlan(null);
                      if (created.jobId) {
                        void navigate({
                          to: '/workflows/templates/imports/$jobId',
                          params: { jobId: created.jobId },
                        });
                      }
                    },
                    onError: (error) =>
                      logger.error('Submitting an update failed', { jobId, error }),
                  }
                );
              }}
            />
          )}

          {/*
            A parked update waits for the decisions its own frozen plan asks for, so the
            plan comes off the job rather than from a fresh preview — an answer given now
            has to be judged against the diff the person actually saw.
          */}
          {job.state === 'awaiting_conflict_resolution' && job.update && (
            <UpdatePanel
              plan={job.update.plan}
              mode="resolve"
              // What was already answered at submit, so the panel shows the decisions
              // taken rather than asking for them again — the route merges, so a
              // re-answer is not required and pretending otherwise would be busywork.
              initialChoices={job.update.choices}
              isSubmitting={resolveConflicts.isPending}
              error={resolveConflicts.error}
              onPreview={undefined}
              onSubmit={(choices: Record<string, UpdateChoice>) =>
                resolveConflicts.mutate(choices, {
                  onError: (error) =>
                    logger.error('Resolving update conflicts failed', { jobId, error }),
                })
              }
            />
          )}

          {/* The plan half is passed alongside the outcome half: they are two
              descriptions of one row (what was promised, what happened) and the
              preview and the job show the same table. */}
          <JobResourceTable rows={job.resourceStates} plan={tablePlan} />

          <JobModelsPanel models={job.models ?? []} settled={job.settled} />

          {/*
            Why rollback is absent on a healthy import, said once rather than as a
            disabled control. There is no uninstall in this release — removing a healthy,
            in-use import is a different product decision — and a user who came here
            looking for one deserves the reason instead of a greyed-out button.

            Only on a GENUINELY clean completion. A `completed` job can still carry
            `created_inactive` rows: a refused activation records the
            reason and the job resolves `completed` — and telling that user the
            import "finished cleanly" is false about the one thing they came to
            check. The counts are the server's; the rows below carry the
            per-resource reason.
          */}
          {/*
            Adoption, said plainly. An import that found what it needed already running
            created nothing, and a page that only ever reports what was created leaves the
            reader to conclude nothing happened — or that it failed. Stated for a partial
            adoption too, because "3 created, 1 reused" is the case where a silent reuse is
            most confusing: the counts would not add up to the plan.
          */}
          {job.counts.reused > 0 && (
            <p className="text-text-secondary text-xs">
              {t('templates:JOB.REUSED_EXISTING', { amount: job.counts.reused })}
            </p>
          )}

          {/* An uninstall is the removal this note says is unavailable. */}
          {job.state === 'completed' &&
            !isUninstall &&
            (job.counts.createdInactive > 0 ? (
              <p className="text-xs" style={{ color: 'var(--tier-warning-ink)' }}>
                {t('templates:JOB.COMPLETED_WITH_INACTIVE', {
                  amount: job.counts.createdInactive,
                })}
              </p>
            ) : (
              <p className="text-text-secondary text-xs">{t('templates:ROLLBACK.NO_UNINSTALL')}</p>
            ))}

          <RollbackConfirmDialog
            isOpen={confirmingRollback}
            onClose={() => setConfirmingRollback(false)}
            candidates={job.rollbackCandidates ?? []}
            isPending={action.isPending}
            onConfirm={() => {
              setConfirmingRollback(false);
              action.mutate('rollback', {
                onError: (error) => logger.error('Rollback failed', { jobId, error }),
              });
            }}
          />

          {job.settled && (
            <div>
              <Button
                size="sm"
                variant="secondary"
                onPress={() => navigate({ to: '/workflows/templates' })}
              >
                {t('templates:JOB.BACK_TO_CATALOG')}
              </Button>
            </div>
          )}
        </>
      )}
    </div>
  );
}
