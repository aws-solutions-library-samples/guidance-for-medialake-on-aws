/**
 * The management surface's side panel: source & currency, version history, and manage.
 *
 * A right-placement `Dialog`, the drawer the repo already uses for `IndexDetailPanel` — the
 * mockup's own header calls this "side-panel container grammar (asset-detail precedent),
 * not a modal", and that is what this primitive is.
 *
 * ## Every action either works or explains itself
 *
 * `rowAffordances` returns a REASON per action rather than a boolean, and a disabled control
 * renders that reason as its description. This feature has shipped a live-looking dead
 * affordance six times; the cure each time was the same, so the model owes the reason and
 * the surface owes rendering it.
 *
 * ## What the panel does NOT claim
 *
 * The mockup's "What changed in v5 — view-level diff" section and its re-adopt pair are
 * ACs, and they need a Templates currency read that does not exist yet. Rather
 * than render an empty section that looks broken, the Source card states that currency is
 * unavailable and why. A section that promised a diff and showed nothing would be the
 * "renderer's empty-state copy is a specification" failure, inverted.
 */

import { useMemo } from 'react';
import { useI18n } from '@/i18n';
import { Button, Chip, Dialog, Spinner, toast } from '@/shared/components/ui/primitives';
import { formatDate } from '@/shared/utils/format';
import { useEntityViewPermissions } from '@/authorization/hooks';
import type { ViewOverviewItem } from '../api/overview';
import { useArchiveView, useRollbackView } from '../api/overview';
import { useTemplateDiff } from '../api/templateDiff';
import { useViewVersions } from '../api/versions';
import { useDiscardWizardProgress } from '../api/wizard';
import { TemplateDriftSection } from './TemplateDriftSection';
import { RebuildSection } from './RebuildSection';
import {
  consumersSeeLabelKey,
  flagIsCounted,
  flagLabelKey,
  flagVariant,
  sourceLabelKey,
  rowAffordances,
  statusLabelKey,
  statusVariant,
  statusVersion,
} from '../model/viewsList';

export interface ViewDetailPanelProps {
  /** The selected row, or `null` to hide the panel. */
  item: ViewOverviewItem | null;
  onClose: () => void;
  onEdit: (entityTypeId: string) => void;
  /**
   * Open the guided-creation wizard for this type.
   *
   * Optional so the panel keeps rendering for a caller that has no wizard route yet; the
   * buttons stay disabled-with-reason in that case rather than silently doing nothing when
   * pressed, which is the dead affordance this feature's affordance model exists to stop.
   */
  onStartWizard?: (entityTypeId: string, from?: 'clone') => void;
}

/** A labelled section, matching the mockup's uppercase group headers. */
function Group({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <section className="mt-5 first:mt-0">
      <h3 className="text-[10px] font-bold uppercase tracking-[0.1em] text-[var(--color-text-secondary)] mb-2">
        {label}
      </h3>
      {children}
    </section>
  );
}

/** The glass card the mockup wraps each section's content in. */
function Card({ children }: { children: React.ReactNode }) {
  return (
    <div className="rounded-xl border border-[var(--surface-border)] surface-backdrop p-3">
      {children}
    </div>
  );
}

/** A one-line explanation under a section. The mockup's `.pnote`. */
function Note({ children }: { children: React.ReactNode }) {
  return (
    <p className="mt-2 text-xs leading-relaxed text-[var(--color-text-secondary)]">{children}</p>
  );
}

export function ViewDetailPanel({ item, onClose, onEdit, onStartWizard }: ViewDetailPanelProps) {
  const { t } = useI18n(['entities', 'common']);
  const { canUpdate, canPublish, canCreate, canDelete } = useEntityViewPermissions();
  const archive = useArchiveView();
  const rollback = useRollbackView();
  const discardWizard = useDiscardWizardProgress();

  const entityTypeId = item?.entityTypeId ?? '';
  // Only fetched while the panel is open on a type that HAS history — a draft-only view has
  // no versions, and asking would be a request whose answer is known to be empty.
  const versions = useViewVersions(entityTypeId, {
    enabled: Boolean(item) && (item?.versionCount ?? 0) > 0,
  });

  // Currency, diff and the re-adopt decision — one read, only while the panel is open. It is
  // NOT gated on the row's `sourceCurrency`: that value is the same live read folded into the
  // list, so gating on it would make the panel's answer depend on the list's, and a row whose
  // currency came back `unknown` is exactly the one whose panel should try again.
  const drift = useTemplateDiff(entityTypeId, { enabled: Boolean(item) });

  const affordances = useMemo(
    () => (item ? rowAffordances(item, { canUpdate, canPublish, canCreate, canDelete }) : null),
    [item, canUpdate, canPublish, canCreate, canDelete]
  );

  // Rendered as nothing rather than as a closed Dialog: the drawer's exit animation is the
  // Dialog's own, and it has already run by the time `item` clears.
  if (!item || !affordances) return null;

  const version = statusVersion(item);

  const handleArchive = () => {
    archive.mutate(item.entityTypeId, {
      onSuccess: () => {
        toast.success(t('entities:VIEW_BUILDER.LIST.TOAST.ARCHIVED', { type: label }));
        onClose();
      },
      onError: () => toast.error(t('entities:VIEW_BUILDER.LIST.TOAST.ARCHIVE_FAILED')),
    });
  };

  const handleRollback = (target: number) => {
    rollback.mutate(
      { entityTypeId: item.entityTypeId, version: target },
      {
        onSuccess: () =>
          toast.success(t('entities:VIEW_BUILDER.LIST.TOAST.ROLLED_BACK', { version: target })),
        onError: () => toast.error(t('entities:VIEW_BUILDER.LIST.TOAST.ROLLBACK_FAILED')),
      }
    );
  };

  const label = item.displayName ?? item.entityTypeId;

  const handleDiscardWizard = () => {
    discardWizard.mutate(item.entityTypeId, {
      onSuccess: () => toast.success(t('entities:VIEW_BUILDER.WIZARD.TOAST.DISCARDED')),
      onError: () => toast.error(t('entities:VIEW_BUILDER.WIZARD.TOAST.DISCARD_FAILED')),
    });
  };

  return (
    <Dialog
      isOpen
      onClose={onClose}
      size="md"
      placement="right"
      aria-label={t('entities:VIEW_BUILDER.LIST.PANEL.ARIA', { type: label })}
    >
      <div className="flex flex-col h-full" data-testid="views-detail-panel">
        <header className="pb-3 border-b border-[var(--surface-border)]">
          <h2 className="text-lg font-semibold text-[var(--color-text)] truncate">{label}</h2>
          <div className="mt-2 flex flex-wrap items-center gap-1.5">
            <Chip size="sm" variant={statusVariant(item.status)}>
              {t(`entities:${statusLabelKey(item.status)}`, { version: version ?? '' })}
            </Chip>
            {item.hasDraft && item.status === 'published' ? (
              <Chip size="sm" variant="warning">
                {t('entities:VIEW_BUILDER.LIST.STATUS.DRAFT_IN_PROGRESS', {
                  version: item.draftNextVersion ?? '',
                })}
              </Chip>
            ) : null}
            {item.flags.map((flag) => (
              <Chip key={flag.kind} size="sm" variant={flagVariant(flag)}>
                {t(
                  `entities:${flagLabelKey(flag.kind)}`,
                  flagIsCounted(flag.kind) ? { count: flag.count ?? 0 } : undefined
                )}
              </Chip>
            ))}
          </div>
        </header>

        <div className="flex-1 overflow-y-auto pt-3 pb-6">
          {/* ── Consumers see ─────────────────────────────────────────────── */}
          <Group label={t('entities:VIEW_BUILDER.LIST.PANEL.RESOLUTION')}>
            <Card>
              <p className="text-sm text-[var(--color-text)]">
                {t(`entities:${consumersSeeLabelKey(item.consumersSee)}`)}
              </p>
              <Note>
                {t(`entities:VIEW_BUILDER.LIST.PANEL.RESOLUTION_NOTE.${resolutionNoteKey(item)}`)}
              </Note>
            </Card>
          </Group>

          {/* ── Source & currency ─────────────────────────────────────────── */}
          <Group label={t('entities:VIEW_BUILDER.LIST.PANEL.SOURCE')}>
            <Card>
              <p className="text-sm text-[var(--color-text)]">
                {t(`entities:${sourceLabelKey(item) ?? 'VIEW_BUILDER.LIST.SOURCE.NONE'}`)}
              </p>
              {item.sourceTemplate ? (
                <p className="mt-1 text-xs text-[var(--color-text-secondary)]">
                  {item.sourceVersion
                    ? t('entities:VIEW_BUILDER.LIST.SOURCE.IMPORTED_AT', {
                        template: item.sourceTemplate,
                        version: item.sourceVersion,
                      })
                    : item.sourceTemplate}
                </p>
              ) : null}
              {/* Currency, the diff and the two choices. This card used to end
                  with a sentence explaining that currency was unknowable; the section below
                  is what replaced it, and it owns the whole upstream conversation. */}
              <div className="mt-3 border-t border-[var(--surface-border)] pt-3">
                <TemplateDriftSection
                  entityTypeId={item.entityTypeId}
                  data={drift.data ?? null}
                  isLoading={drift.isLoading}
                  isError={drift.isError}
                />
              </div>
              {/* "rebuild from the current schema". Beside the upstream conversation
                  rather than inside it, because they answer different questions — re-adopt takes
                  someone else's newer RELEASE, a rebuild re-runs THIS view's own recipe against
                  today's facts. A tenant-authored AI view has no release and every re-adopt state
                  to say so; it still has a rebuild. */}
              <div className="mt-3 border-t border-[var(--surface-border)] pt-3">
                <RebuildSection
                  entityTypeId={item.entityTypeId}
                  // The SERVER's decision, passed through. This panel used to hand over the
                  // provenance and let the section re-derive it, which diverged from the route in
                  // both directions — see `rebuildRefusalKey`.
                  rebuildRefusal={item.rebuildRefusal}
                  draftRevision={item.hasDraft ? (item.draftRevision ?? null) : null}
                />
              </div>
            </Card>
          </Group>

          {/* ── Drift ─────────────────────────────────────────────────────── */}
          <Group label={t('entities:VIEW_BUILDER.LIST.PANEL.DRIFT')}>
            <Card>
              {item.checkedAt === null ? (
                // Never checked. NOT "clean" — the drift plane has produced no conclusion
                // about this view at all, and saying otherwise would invent a pass.
                <p className="text-sm text-[var(--color-text-secondary)]">
                  {t('entities:VIEW_BUILDER.LIST.PANEL.NEVER_CHECKED')}
                </p>
              ) : (
                <>
                  <p className="text-xs text-[var(--color-text-secondary)]">
                    {t('entities:VIEW_BUILDER.LIST.PANEL.CHECKED_AT', {
                      when: formatDate(item.checkedAt),
                    })}
                  </p>
                  {!item.fieldSetResolved ? (
                    <Note>{t('entities:VIEW_BUILDER.LIST.PANEL.UNCHECKED_BINDINGS')}</Note>
                  ) : null}
                  {item.flags.length === 0 && item.fieldSetResolved ? (
                    <p className="mt-1 text-sm text-[var(--color-text)]">
                      {t('entities:VIEW_BUILDER.LIST.PANEL.CLEAN')}
                    </p>
                  ) : null}
                  <ul className="mt-2 space-y-1.5">
                    {item.flags.map((flag) => (
                      <li key={flag.kind} className="text-sm text-[var(--color-text)]">
                        {flag.message}
                      </li>
                    ))}
                  </ul>
                </>
              )}
            </Card>
          </Group>

          {/* ── Version history ───────────────────────────────────────────── */}
          <Group label={t('entities:VIEW_BUILDER.LIST.PANEL.HISTORY')}>
            <Card>
              {item.versionCount === 0 ? (
                <p className="text-sm text-[var(--color-text-secondary)]">
                  {t('entities:VIEW_BUILDER.LIST.PANEL.NO_HISTORY')}
                </p>
              ) : versions.isLoading ? (
                <div className="flex justify-center py-6">
                  <Spinner size="sm" label={t('common:ACCESSIBILITY.LOADING')} />
                </div>
              ) : versions.isError ? (
                <p className="text-sm text-danger">{t('common:ERRORS.LOAD_FAILED')}</p>
              ) : (
                <ul className="divide-y divide-[var(--surface-border)]">
                  {(versions.data?.items ?? []).map((entry) => (
                    <li key={entry.version} className="flex items-start gap-3 py-2">
                      <span className="font-mono text-xs font-bold text-[var(--color-text)] shrink-0">
                        {t('entities:VIEW_BUILDER.LIST.PANEL.VERSION_BADGE', {
                          version: entry.version,
                        })}
                      </span>
                      <span className="flex-1 min-w-0 text-xs text-[var(--color-text-secondary)]">
                        {t('entities:VIEW_BUILDER.LIST.PANEL.VERSION_META', {
                          who: entry.createdBy ?? t('common:LABELS.UNKNOWN'),
                          when: entry.createdAt ? formatDate(entry.createdAt) : '—',
                        })}
                      </span>
                      {entry.isCurrent ? (
                        <span className="shrink-0 text-xs font-bold text-[var(--status-success-text)]">
                          {t('entities:VIEW_BUILDER.LIST.PANEL.CURRENT')}
                        </span>
                      ) : (
                        <Button
                          size="sm"
                          variant="ghost"
                          isDisabled={affordances.rollback !== null || rollback.isPending}
                          onPress={() => handleRollback(entry.version)}
                          aria-describedby={
                            affordances.rollback ? 'views-panel-rollback-reason' : undefined
                          }
                        >
                          {t('entities:VIEW_BUILDER.LIST.PANEL.ROLL_BACK')}
                        </Button>
                      )}
                    </li>
                  ))}
                </ul>
              )}
            </Card>
            {/* No note at all when there is no history: the card above already says "no
                published versions yet", and repeating the refusal underneath printed the
                SAME sentence twice in one panel — the archive refusal uses it too. A
                disabled control still owes a reason; here the card is the reason. */}
            {item.versionCount === 0 ? null : affordances.rollback ? (
              <Note>
                <span id="views-panel-rollback-reason">
                  {t(`entities:${affordances.rollback}`)}
                </span>
              </Note>
            ) : (
              <Note>{t('entities:VIEW_BUILDER.LIST.PANEL.ROLLBACK_NOTE')}</Note>
            )}
          </Group>

          {/* ── Guided creation ──────────────────────────────────────────── */}
          {/* Placed above Manage because on the rows that have it — a type with
              no view of its own — this is the ONLY action that does anything, and the
              mockup's create entry points belong where the eye lands first. */}
          <Group label={t('entities:VIEW_BUILDER.LIST.PANEL.CREATE')}>
            <div className="flex flex-wrap gap-2">
              <Button
                size="sm"
                isDisabled={affordances.create !== null}
                onPress={() => onStartWizard?.(item.entityTypeId)}
                aria-describedby={affordances.create ? 'views-panel-create-reason' : undefined}
                data-testid="views-panel-start-wizard"
              >
                {t('entities:VIEW_BUILDER.LIST.PANEL.START_WIZARD')}
              </Button>
              <Button
                size="sm"
                variant="ghost"
                isDisabled={affordances.cloneWithWizard !== null}
                onPress={() => onStartWizard?.(item.entityTypeId, 'clone')}
                aria-describedby={
                  affordances.cloneWithWizard ? 'views-panel-clone-reason' : undefined
                }
                data-testid="views-panel-clone-with-wizard"
              >
                {t('entities:VIEW_BUILDER.LIST.PANEL.CLONE_WITH_WIZARD')}
              </Button>
              <Button
                size="sm"
                variant="ghost"
                isDisabled={affordances.resumeWizard !== null}
                onPress={() => onStartWizard?.(item.entityTypeId)}
                aria-describedby={
                  affordances.resumeWizard ? 'views-panel-resume-reason' : undefined
                }
                data-testid="views-panel-resume-wizard"
              >
                {t('entities:VIEW_BUILDER.LIST.PANEL.RESUME_WIZARD')}
              </Button>
              <Button
                size="sm"
                variant="danger"
                isDisabled={affordances.discardWizard !== null || discardWizard.isPending}
                onPress={handleDiscardWizard}
                aria-describedby={
                  affordances.discardWizard ? 'views-panel-discard-wizard-reason' : undefined
                }
                data-testid="views-panel-discard-wizard"
              >
                {t('entities:VIEW_BUILDER.LIST.PANEL.DISCARD_WIZARD')}
              </Button>
            </div>
            {/* Saved answers say WHO left them and WHEN: "resume" on a colleague's
                abandoned wizard is a different act from resuming your own, and a surface
                that did not say so would let one author quietly adopt another's work. */}
            {item.wizardInProgress ? (
              <Note>
                {t('entities:VIEW_BUILDER.LIST.PANEL.WIZARD_SAVED', {
                  who: item.wizardUpdatedBy ?? t('common:LABELS.UNKNOWN'),
                  when: item.wizardUpdatedAt ? formatDate(item.wizardUpdatedAt) : '—',
                })}
              </Note>
            ) : null}
            {affordances.create ? (
              <Note>
                <span id="views-panel-create-reason">{t(`entities:${affordances.create}`)}</span>
              </Note>
            ) : null}
            {affordances.cloneWithWizard ? (
              // Only when the row is a platform default in the first place: printing
              // "there is no platform default to customize" under every other row would be
              // three refusals stacked on one card.
              item.status === 'platform-default' ? (
                <Note>
                  <span id="views-panel-clone-reason">
                    {t(`entities:${affordances.cloneWithWizard}`)}
                  </span>
                </Note>
              ) : null
            ) : (
              <Note>{t('entities:VIEW_BUILDER.LIST.PANEL.CLONE_NOTE')}</Note>
            )}
            {affordances.resumeWizard && item.wizardInProgress ? (
              <Note>
                <span id="views-panel-resume-reason">
                  {t(`entities:${affordances.resumeWizard}`)}
                </span>
              </Note>
            ) : null}
            {affordances.discardWizard && item.wizardInProgress ? (
              <Note>
                <span id="views-panel-discard-wizard-reason">
                  {t(`entities:${affordances.discardWizard}`)}
                </span>
              </Note>
            ) : null}
          </Group>

          {/* ── Manage ────────────────────────────────────────────────────── */}
          <Group label={t('entities:VIEW_BUILDER.LIST.PANEL.MANAGE')}>
            <div className="flex flex-wrap gap-2">
              <Button
                size="sm"
                isDisabled={affordances.edit !== null}
                onPress={() => onEdit(item.entityTypeId)}
                aria-describedby={affordances.edit ? 'views-panel-edit-reason' : undefined}
              >
                {t('entities:VIEW_BUILDER.LIST.PANEL.EDIT')}
              </Button>
              <Button
                size="sm"
                variant="danger"
                isDisabled={affordances.archive !== null || archive.isPending}
                onPress={handleArchive}
                aria-describedby={affordances.archive ? 'views-panel-archive-reason' : undefined}
              >
                {t('entities:VIEW_BUILDER.LIST.PANEL.ARCHIVE')}
              </Button>
            </div>
            {affordances.edit ? (
              <Note>
                <span id="views-panel-edit-reason">{t(`entities:${affordances.edit}`)}</span>
              </Note>
            ) : null}
            {affordances.archive ? (
              <Note>
                <span id="views-panel-archive-reason">{t(`entities:${affordances.archive}`)}</span>
              </Note>
            ) : (
              <Note>{t('entities:VIEW_BUILDER.LIST.PANEL.ARCHIVE_NOTE', { type: label })}</Note>
            )}
            {/* The delete rule, stated rather than offered: there is no hard-delete route
                for a view, and the discard that DOES exist acts on a draft. */}
            <Note>
              {t(`entities:${affordances.discardDraft ?? 'VIEW_BUILDER.LIST.PANEL.DISCARD_NOTE'}`)}
            </Note>
          </Group>
        </div>
      </div>
    </Dialog>
  );
}

/**
 * Which explanation the resolution card carries.
 *
 * Keyed off the PAIR, not off either half: "archived, and readers get the platform default"
 * needs a different sentence from "draft, and readers get nothing of yours", and both are
 * more useful than restating the label the card already shows.
 *
 * The `DRAFT_OVER_PLATFORM` case was missing and printed "this tenant has no view of its
 * own" on a type that had an unpublished draft — observed on a live account. There are three
 * ways to land on `platform-default` (never had one, archived one, drafting one) and each is
 * a different thing to tell an admin, so each gets its own sentence.
 */
function resolutionNoteKey(item: ViewOverviewItem): string {
  if (item.consumersSee === 'this-view') return 'THIS_VIEW';
  if (item.consumersSee === 'platform-default') {
    if (item.status === 'archived') return 'ARCHIVED_TO_PLATFORM';
    if (item.hasDraft) return 'DRAFT_OVER_PLATFORM';
    return 'PLATFORM';
  }
  return item.hasDraft ? 'DRAFT_ONLY' : 'FALLBACK';
}
