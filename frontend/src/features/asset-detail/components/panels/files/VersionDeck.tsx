/**
 * VersionDeck — one collapsible deck per representation (Files contract).
 *
 * Collapsed (the default) the deck is an identity line: display name, current
 * version, purpose tags, ⭑ original / 🧊 archived / ▶ In player pills, size, and
 * the ⧉ versions pill bottom-right. That is what you scan a list of
 * representations for. Everything that requires reading rather than scanning —
 * the spec grid, the ⧗ History fan, the 🗄 Files list, and internal IDs/URIs
 * behind Technical details — sits behind the disclosure.
 *
 * A history row whose bytes still exist (`restorable`) can be played and downloaded:
 * each version records the S3 object version its bytes are, and the Asset Service
 * signs that version. A row whose bytes are gone (overwritten
 * in an unversioned bucket, or removed from S3) says why, and keeps View only.
 */

import { memo, useCallback, useEffect, useRef, useState } from 'react';
import { clsx } from 'clsx';
import {
  Archive,
  Check,
  ChevronDown,
  ChevronRight,
  CloudDownload,
  CloudUpload,
  Copy,
  Database,
  Download,
  History,
  Play,
  CircleDot,
  RotateCcw,
  Scissors,
  Star,
} from 'lucide-react';
import { useI18n } from '@/i18n';
import { useAssetPermissions, useStorageTieringPermissions } from '@/authorization';
import { useDownloads } from '@/features/downloads';
import { useDisclosureCommand, type DisclosureCommand } from '@/shared/components/panel';
import { Button, Dialog, toast } from '@/shared/components/ui/primitives';
import { logger } from '@/utils/logger';
import { formatDateTime } from '@/shared/utils/format';
import { formatFileSize } from '../../../utils/metadata-formatters';
import { RECEIVING_STORAGE_STATUS } from '@/shared/components/cards';
import {
  useRepresentationVersions,
  useRestoreRepresentationVersion,
  type RepresentationVersion,
  type RestoreRequestState,
} from '../../../api/versions';
import { useNamespaceFormats } from '../../../api/namespace-catalog';
import { managedObjectKey } from '../../../api/playback';
import { TECHNICAL_PREFIX } from './deck-utils';
import { restoreErrorMessage, versionNote } from './versionDeckText';
import { RetrieveDialog } from './RetrieveDialog';
import { StorageTierDialog } from './StorageTierDialog';
import { useAssetStorage } from '../../../api/storageTiering';
import { useAssetDetailActions, usePlaybackSelection } from '../../../store/assetDetailStore';
import type { AssetRepresentation } from '../../../types';
import type { AssetFocus } from '../../../store/assetDetailStore';
import {
  byteLocations,
  compactBytes,
  deckName,
  reframeClipWindow,
  deckStorageTier,
  displayPurpose,
  humanizePurpose,
  isRendition,
  renditionName,
  renditionState,
  specEntries,
  stemName,
} from './deck-utils';
import { OriginalLocation } from './OriginalLocation';
import { RenditionDeckBody } from './RenditionDeckBody';
import { TechnicalTable } from './TechnicalTable';
import { readTechnicalShape } from './technical-model';

/** How a source rendition's deck is marked. */
export interface RenditionMarks {
  /** The rendition the provider plays (`sourceRenditions.playingExternalId`). */
  playing?: boolean;
  /** On a derived asset's origin renditions: whether it holds the derived range. */
  covers?: boolean;
  /** On a derived asset's origin renditions: the rendition it was made from. */
  madeFrom?: boolean;
}

export interface VersionDeckProps {
  assetId: string;
  rep: AssetRepresentation;
  /** True when the player resolved THIS rep as its source (▶ In player). */
  inPlayer: boolean;
  /**
   * Non-null when a deep link (`?rep=&comp=&v=`) targets THIS deck. Opens the
   * relevant disclosures, highlights the deck, and scrolls it into view.
   */
  focus?: AssetFocus | null;
  /** Collapse-all / expand-all command from the section toolbar. */
  disclosure?: DisclosureCommand | null;
  /** A source rendition's marks; present only on a rendition deck. */
  renditionMarks?: RenditionMarks;
  /**
   * Another asset's representation shown by reference (a derived asset's origin
   * renditions): no download, no history, no restore.
   */
  readOnly?: boolean;
}

/**
 * Tells the user once when a restore they watched finishes, completed or failed.
 * Returns `watch(requestedAt)`, for a restore this page asked for: a copy can finish
 * before the next poll, so the page would never see it in flight.
 */
function useRestoreOutcomeToast(
  request: RestoreRequestState | null | undefined,
  labelById: Map<string, string>,
  t: (key: string, vars?: Record<string, unknown>) => string
): (requestedAt: string | undefined, label: string) => void {
  // The request last seen in flight (or asked for here), by when it was requested, with
  // the label the version had then. Labels are positions: when the copy registers,
  // retention can prune the oldest version and every label shifts, so the toast names
  // the version as the user saw it. Only such a request is announced: opening a page
  // whose last restore failed an hour ago shows the failed row, but does not toast.
  const watched = useRef<{ requestedAt: string; label: string } | null>(null);
  const [asked, setAsked] = useState(0);
  useEffect(() => {
    if (!request) return;
    if (request.status === 'requested') {
      if (watched.current?.requestedAt !== request.requestedAt) {
        watched.current = {
          requestedAt: request.requestedAt,
          label: labelById.get(request.versionId) ?? '',
        };
      }
      return;
    }
    if (watched.current?.requestedAt !== request.requestedAt) return;
    const label = watched.current.label;
    watched.current = null;
    if (request.status === 'completed') {
      toast.success(
        t('DETAIL.SHELL.FILES.RESTORE_COMPLETED_TOAST', {
          label,
          result: (request.resultVersionId && labelById.get(request.resultVersionId)) || '',
        })
      );
    } else if (request.status === 'failed') {
      toast.error(t('DETAIL.SHELL.FILES.RESTORE_COPY_FAILED', { label }));
    } else {
      toast.warning(t('DETAIL.SHELL.FILES.RESTORE_EXPIRED', { label }));
    }
    // `asked` re-runs the check when the 202 arrives after the listing already settled.
  }, [request, labelById, t, asked]);
  return useCallback((requestedAt: string | undefined, label: string) => {
    if (!requestedAt) return;
    watched.current = { requestedAt, label };
    setAsked((n) => n + 1);
  }, []);
}

const pillClass =
  'inline-flex items-center gap-1 rounded-full border px-1.5 py-0.5 text-[9px] font-bold uppercase whitespace-nowrap';

/**
 * Component rows shown before the "＋N more files" pill takes over.
 *
 * A package representation can carry a dozen components with two locations each,
 * and now that opening a deck opens its component list too, an uncapped list made
 * the card 2700px tall — nearly twice the panel viewport — burying every other
 * file below it. Four covers the ordinary cases (a proxy has one; a filmstrip has
 * a VTT plus a frame sequence) so the cap only engages where it is needed.
 */
const VISIBLE_COMPONENTS = 4;

export const VersionDeck = memo(function VersionDeck({
  assetId,
  rep,
  inPlayer,
  focus,
  disclosure = null,
  renditionMarks,
  readOnly = false,
}: VersionDeckProps) {
  const { t } = useI18n(['assets', 'common']);
  const { selectPlaybackFile } = useAssetDetailActions();
  const selection = usePlaybackSelection(assetId);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [filesOpen, setFilesOpen] = useState(false);
  const [inspectedVersion, setInspectedVersion] = useState<string | null>(null);

  // A deep link arrives as a prop, possibly after the first render, so the
  // disclosures are DERIVED rather than seeded into useState — an initial value
  // would never react to it. The user's own toggle still wins by OR: following a
  // link opens the file list, and the target stays reachable.
  const focusedComponentId = focus?.componentId ?? null;
  const focusedVersion = focus?.version ?? null;
  const showFiles = filesOpen || focusedComponentId !== null;
  // null = nobody has pressed the pill yet, so a deep link may force the tail
  // open. Once pressed, the reader's choice wins outright — keyed on
  // `showAll || focusedIsHidden` the "Show fewer files" press was a dead control
  // whenever the link had forced the expansion, which is the same class of bug
  // as the collapse-all-pins-the-header one this branch fixes elsewhere.
  const [showAllComponents, setShowAllComponents] = useState<boolean | null>(null);

  const allComponents = rep.components ?? [];
  // A deep link naming a component in the hidden tail must not point at nothing —
  // the cap yields to the link, until the reader says otherwise.
  const focusedIsHidden =
    focusedComponentId != null &&
    allComponents.findIndex((comp) => comp.componentId === focusedComponentId) >=
      VISIBLE_COMPONENTS;
  const componentsUncapped = showAllComponents ?? focusedIsHidden;
  const visibleComponents = componentsUncapped
    ? allComponents
    : allComponents.slice(0, VISIBLE_COMPONENTS);
  // Gated on the LIST being longer than the cap, not on how many are currently
  // hidden: keyed off the hidden count the pill unmounted the moment it was used,
  // leaving no way back to the short list.
  const componentsAreCapped = allComponents.length > VISIBLE_COMPONENTS;
  const hiddenComponentCount = allComponents.length - VISIBLE_COMPONENTS;
  const showHistory = historyOpen || focusedVersion !== null;
  const hasPotentialHistory =
    !readOnly && (focusedVersion !== null || rep.currentVersionId != null);
  const inspecting = inspectedVersion ?? focusedVersion;

  // The deck's own disclosure is SEEDED from a deep link rather than derived from
  // it. `focus` stays set for the life of the page, so OR-ing it into the open
  // state pinned the targeted deck open: the header click flipped `expanded` with
  // no visible effect and `aria-expanded` was stuck reporting true. Seeding opens
  // the card for the link and still lets the reader close it afterwards.
  //
  // Adjusted DURING RENDER on a change of target, not in an effect — the link can
  // arrive after the first render, which a `useState` initialiser alone would
  // miss, and setState in an effect costs a second render pass (React's
  // "adjusting state when a prop changes"; `LeftSidebar` uses the same idiom).
  const focusKey = focus ? `${focus.representationId}:${focus.componentId ?? ''}` : null;
  // Disclosure is shared with collapse-all / expand-all. The hook owns the local
  // state so a standing "collapse all" cannot pin this header dead.
  const {
    isOpen,
    setOpen: setExpanded,
    toggle: toggleExpanded,
  } = useDisclosureCommand(disclosure, focus != null);
  const [seededFocusKey, setSeededFocusKey] = useState(focusKey);
  if (focusKey !== seededFocusKey) {
    setSeededFocusKey(focusKey);
    if (focusKey) setExpanded(true);
  }

  // Opening a deck opens ALL of it — the version fan and the component list
  // included. Three separate disclosures meant three clicks to see one file's
  // full story, and the two inner ones gave no hint they were hiding anything.
  // Closing resets them, so the next open is a full expand again rather than
  // restoring whatever half-collapsed state was left behind.
  //
  // Adjusted during render on the transition (not in an effect) so the sections
  // are already open on the first painted frame; an effect would flash the
  // collapsed state first. The sections stay independently collapsible
  // afterwards — this sets them, it does not pin them.
  const [seenOpen, setSeenOpen] = useState(isOpen);
  if (isOpen !== seenOpen) {
    setSeenOpen(isOpen);
    setHistoryOpen(isOpen);
    setFilesOpen(isOpen);
  }

  const { data: history, isLoading: historyLoading } = useRepresentationVersions(
    assetId,
    rep.representationId,
    showHistory && hasPotentialHistory
  );
  const restoreMutation = useRestoreRepresentationVersion(assetId);
  // Restore is an update of the asset (the route needs `assets:update`): a viewer is
  // not offered it at all, rather than offered it and refused.
  const { canUpdate: canRestore } = useAssetPermissions();
  // A second press before the first answers must not send a second request: the
  // mutation's `isPending` only updates on the next render, a ref updates at once.
  const restoreInFlight = useRef(false);
  const [confirmRow, setConfirmRow] = useState<RepresentationVersion | null>(null);

  // A source rendition is named after the provider's rendition, not its purpose: every
  // rendition of a source shares `source/original`, so the purpose tells them apart not
  // at all. Its state replaces the file pills; it holds no managed bytes to download.
  const rendition = isRendition(rep);
  const state = rendition ? renditionState(rep) : null;
  const name = rendition
    ? t('DETAIL.SHELL.FILES.RENDITIONS.DECK_TITLE', { name: renditionName(rep) })
    : deckName(rep.purposes, rep.technical);
  const technicalShape = rendition ? null : readTechnicalShape(rep.technical);
  const showDownload = !rendition && !readOnly;
  // Tier pill + download. Offline bytes still get a Download button: pressing it opens
  // the restore dialog with the wait for each retrieval speed.
  const storageTier = deckStorageTier(rep);
  const archived = storageTier !== 'online';
  // The upload is still arriving (S3 GetPart first-part intake): the asset was
  // registered from its first part, so it has no size and its bytes are incomplete.
  // The representation's own rollup stays null while receiving (observed live on the
  // asset read), so its locations are the source of truth; the rollup is checked too.
  const receiving =
    rep.effectiveStorageStatus === RECEIVING_STORAGE_STATUS ||
    (rep.components ?? []).some((comp) =>
      byteLocations(comp.locations).some((loc) => loc.storageStatus === RECEIVING_STORAGE_STATUS)
    );
  // Storage tiering: "Move to tier…" needs assets:tier,
  // "Retrieve…" assets:restore. Both read the storage model lazily, when a dialog opens.
  const { canTier, canRetrieve } = useStorageTieringPermissions();
  const [tierDialogOpen, setTierDialogOpen] = useState(false);
  const [retrieveDialogOpen, setRetrieveDialogOpen] = useState(false);
  const { data: storage } = useAssetStorage(assetId, tierDialogOpen || retrieveDialogOpen);
  const repStorage =
    storage?.representations.find((r) => r.representationId === rep.representationId) ?? null;
  const { download, canDownload } = useDownloads();
  const downloadRep = (componentId?: string) =>
    void download([
      {
        assetId,
        representationId: rep.representationId,
        versionId: rep.currentVersionId ?? undefined,
        componentId,
      },
    ]);
  const queuedFor =
    (rep.components ?? [])
      .flatMap((c) => byteLocations(c.locations))
      .map((loc) => loc.tierTag)
      .find((tag) => !!tag) ?? null;
  // Once the version list has loaded it is authoritative (it includes the current
  // version). Until then, the summary the asset read carries: computed server-side for
  // the current set of versions, so the collapsed card shows its version on first paint.
  const versionCount = history
    ? history.versions.length
    : (rep.versionSummary?.versionCount ?? null);
  const currentLabel = history
    ? (history.versions.find((v) => v.current)?.label ?? history.currentDetail?.label ?? null)
    : (rep.versionSummary?.currentLabel ?? null);
  // A stem's name is in the title, so the spec grid does not repeat it.
  const technicalFormats = useNamespaceFormats(TECHNICAL_PREFIX);
  const specs = specEntries(rep.technical, stemName(rep.technical) ? ['stem'] : [], [
    rep.technicalFormats,
    technicalFormats,
  ]);
  const purposes = [...new Set(rep.purposes)];
  // The purpose the HEADER already shows. Chipping it again said the same word
  // twice on every deck ("Thumbnail" + "thumbnail"), because `displayPurpose`
  // promotes one purpose into the title. Chips share `humanizePurpose` with the
  // header, so a chip cannot read `still/thumbnail` while the header reads
  // `Thumbnail`. A chip now only appears for an
  // ADDITIONAL purpose — a rep that is both a viewing proxy and a thumbnail —
  // which is the case the chips were for.
  const shownPurpose = displayPurpose(rep.purposes);
  const extraPurposes = purposes.filter(
    (purpose) => purpose !== 'source/original' && purpose !== shownPurpose
  );
  // `source/original` keeps a chip of its own: the ⭑ marks THE original and
  // carries its provenance tooltip, which the title cannot. Where the title
  // already names the original the chip drops its text and shows just the star,
  // so the marker survives without the repetition.
  //
  // The redundancy test compares the PURPOSE, not the rendered label, so it keeps
  // working when a label is reworded.
  // A source rendition's purposes say what its bytes are (a stopped run is
  // `source/original` too), not which one is THE original: among renditions only the one
  // carrying the provenance stamp (`originalSource`) gets the marker.
  const isSourceOriginal = rendition
    ? rep.originalSource != null
    : purposes.includes('source/original') || rep.originalSource != null;
  const originalChipIsRedundant = shownPurpose === 'source/original';
  // The ⭑ marker rides the identity row when it is the icon-only form: it is
  // ~16px and says "this is the original", which is identity rather than state.
  // Giving it a row of its own left the original's deck with a near-empty second row.
  const starOnIdentityRow = isSourceOriginal && originalChipIsRedundant;
  // Row 2 exists only for flags that carry TEXT — those are what actually
  // crowded the header. A deck with none stays a single line.
  // A rendition cut from a segment says which window it covers; the whole-asset
  // rendition of the same ratio has no pill, which is the difference between them.
  const clipWindow = reframeClipWindow(rep.technical);
  const hasTextFlags =
    rendition ||
    extraPurposes.length > 0 ||
    (isSourceOriginal && !originalChipIsRedundant) ||
    archived ||
    receiving ||
    inPlayer ||
    clipWindow !== null;

  /**
   * The ⭑ original marker. One definition, rendered from whichever header row
   * it belongs on — icon-only from the identity row, with its label from the
   * state row — so the tooltip and provenance wiring cannot drift between them.
   */
  const renderOriginalChip = () => (
    <span
      className={clsx(pillClass, 'shrink-0 border-warning/40 bg-warning/10 text-warning')}
      data-testid={`deck-original-${rep.representationId}`}
      aria-label={originalChipIsRedundant ? t('DETAIL.SHELL.FILES.ORIGINAL') : undefined}
      title={
        rep.originalSource
          ? t('DETAIL.SHELL.FILES.ORIGINAL_TITLE', {
              provider: rep.originalSource.provider ?? '?',
              connector: rep.originalSource.connectorId ?? '?',
              // Humanized, or the tooltip reads "classified as source/original".
              purpose: rep.originalSource.classifiedAs
                ? humanizePurpose(rep.originalSource.classifiedAs)
                : '?',
            })
          : originalChipIsRedundant
            ? t('DETAIL.SHELL.FILES.ORIGINAL')
            : undefined
      }
    >
      <Star size={9} aria-hidden="true" />
      {!originalChipIsRedundant && t('DETAIL.SHELL.FILES.ORIGINAL')}
    </span>
  );

  const handleRestore = (row: RepresentationVersion) => {
    if (restoreInFlight.current) return;
    restoreInFlight.current = true;
    setConfirmRow(null);
    restoreMutation.mutate(
      { repId: rep.representationId, versionId: row.versionId },
      {
        onSuccess: (requested) => {
          restoreInFlight.current = false;
          watchRestore(requested?.requestedAt, row.label);
          // 202: nothing has changed yet. The bytes are copied back in storage and
          // ingest records them as a NEW version shortly after.
          toast.success(t('DETAIL.SHELL.FILES.RESTORED_TOAST', { label: row.label }));
          setInspectedVersion(null);
        },
        onError: (error) => {
          restoreInFlight.current = false;
          logger.error('[VersionDeck] restore failed', { error });
          toast.error(restoreErrorMessage(error, t));
        },
      }
    );
  };

  // Storage order ascending from the API; the fan shows newest first by `orderKey`.
  const fanRows: RepresentationVersion[] = [...(history?.versions ?? [])].sort((a, b) =>
    a.orderKey < b.orderKey ? 1 : a.orderKey > b.orderKey ? -1 : 0
  );
  const labelById = new Map(fanRows.map((row) => [row.versionId, row.label]));
  const restoreRequest = history?.restoreRequest ?? null;
  const restorePending = restoreRequest?.status === 'requested';
  // A version whose bytes the current version already has: copying them back makes no
  // new version, so it is not offered (the server refuses it, RESTORE_ALREADY_CURRENT).
  const currentHash = fanRows.find((row) => row.current)?.contentHash ?? null;
  const watchRestore = useRestoreOutcomeToast(restoreRequest, labelById, t);

  // Bring the deep-linked deck into view, and move focus to the targeted
  // component row so keyboard and screen-reader users land where the link points
  // instead of at the top of the rail. Runs once per target, not on every render.
  const deckRef = useRef<HTMLElement>(null);
  const componentRef = useRef<HTMLDivElement>(null);
  // Which target has already been jumped to. `isOpen` is a dependency of the
  // effect below (the row only exists once the deck opens), so without this a
  // reader who collapsed the deep-linked deck and reopened it by hand would have
  // the scroll and the focus yanked all over again.
  const jumpedToRef = useRef<string | null>(null);

  useEffect(() => {
    if (!focusKey || !isOpen) return;
    if (jumpedToRef.current === focusKey) return;
    jumpedToRef.current = focusKey;
    const target = componentRef.current ?? deckRef.current;
    // Optional call: scrolling is a nicety, and it is absent in jsdom. The
    // highlight and the moved focus are what actually convey the target, so a
    // missing scroll must not throw and take those down with it.
    target?.scrollIntoView?.({ block: 'nearest', behavior: 'smooth' });
    componentRef.current?.focus({ preventScroll: true });
  }, [focusKey, isOpen]);

  return (
    <section
      ref={deckRef}
      id={`version-deck-${rep.representationId}`}
      className={clsx(
        'relative rounded-xl border bg-surface/60 px-3',
        isOpen ? 'pb-4 pt-2.5' : 'py-2',
        // The deep-linked deck is ringed rather than merely scrolled to: in a
        // rail of visually identical decks, arriving at the right scroll offset
        // does not tell the recipient WHICH one the link meant.
        focus ? 'border-primary/60 ring-2 ring-primary/40' : 'border-border'
      )}
      aria-label={name}
      data-focused={focus ? 'true' : undefined}
      data-testid={`version-deck-${rep.representationId}`}
    >
      {/* Header — always visible. Doubles as the disclosure control, so the whole
          identity line is the hit target rather than a lone chevron.

          TWO TIERS, deliberately:
            row 1  chevron · name · version ......................... size
            row 2  ⭑ Original  🧊 Archived  ▶ In player   (only if any apply)

          It was one `flex-wrap` row carrying all of that, which wrapped at an
          arbitrary point depending on how many state pills a deck happened to
          have — so it read as an accident rather than a layout, and the size
          landed at a different x on every deck. Splitting them pins the size to
          the right edge so the column is scannable (you can compare file sizes
          straight down the rail), and the state row costs height only on the
          decks that actually have state. */}
      <div className="flex items-start gap-1.5">
        <button
          type="button"
          onClick={toggleExpanded}
          aria-expanded={isOpen}
          // Only while the body exists: an `aria-controls` pointing at an unmounted
          // id is a dangling IDREF, which AT resolves to nothing.
          aria-controls={isOpen ? `version-deck-body-${rep.representationId}` : undefined}
          data-testid={`version-deck-toggle-${rep.representationId}`}
          className={clsx(
            'flex min-w-0 flex-1 flex-col gap-1 rounded-md text-left',
            'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
          )}
        >
          {/* Row 1 — identity. Never wraps: the name truncates and the size holds
            the right edge. */}
          <span className="flex w-full items-center gap-1">
            <ChevronDown
              size={13}
              aria-hidden="true"
              className={clsx(
                'shrink-0 text-text-tertiary transition-transform duration-150',
                !isOpen && '-rotate-90'
              )}
            />
            <span className="min-w-0 truncate text-sm font-bold text-text" title={name}>
              {name}
            </span>
            {/* The current version, and it has to say so. On its own `v1` was
              ambiguous — the reader could not tell whether it meant "version 1 of
              this file" or "you are looking at version 1". Styled as a quiet pill
              so it reads as a state badge rather than part of the title, with the
              qualifier on hover and for assistive tech. */}
            {currentLabel && (
              <span
                // Not `pillClass`: that vocabulary is uppercase, and a version reads
                // as `v1`, not `V1`. Same pill shape, lower-cased on purpose.
                className={clsx(
                  'inline-flex shrink-0 items-center rounded-full border border-border bg-surface-variant',
                  'px-1.5 py-0.5 font-mono text-[9px] font-bold text-text-secondary whitespace-nowrap'
                )}
                title={t('DETAIL.SHELL.FILES.CURRENT_VERSION')}
                aria-label={`${t('DETAIL.SHELL.FILES.CURRENT_VERSION')} ${currentLabel}`}
              >
                {currentLabel}
              </span>
            )}
            {starOnIdentityRow && renderOriginalChip()}
            {rep.sizeBytes != null ? (
              <span
                className="ml-auto shrink-0 text-[11px] text-text-tertiary"
                title={formatFileSize(rep.sizeBytes)}
              >
                {compactBytes(rep.sizeBytes)}
              </span>
            ) : (
              receiving && (
                <span className="ml-auto shrink-0 text-[11px] text-text-tertiary">
                  {t('DETAIL.SHELL.FILES.SIZE_PENDING')}
                </span>
              )
            )}
          </span>

          {/* Row 2 — state flags. Rendered only when there is state to report, so
            a plain deck stays a single line. */}
          {hasTextFlags && (
            <span className="flex w-full flex-wrap items-center gap-1.5 pl-[18px]">
              {renditionMarks?.playing && state !== 'removed' && (
                <span
                  className={clsx(
                    pillClass,
                    'border-success/40 bg-success/10 text-success normal-case'
                  )}
                  data-testid={`deck-rendition-playing-${rep.representationId}`}
                >
                  <Play size={9} aria-hidden="true" />
                  {t('DETAIL.SHELL.FILES.RENDITIONS.PLAYING')}
                </span>
              )}
              {state && (
                <span
                  className={clsx(
                    pillClass,
                    'normal-case',
                    state === 'growing'
                      ? 'border-warning/40 bg-warning/10 text-warning'
                      : state === 'removed'
                        ? 'border-danger/40 bg-danger/10 text-danger'
                        : 'border-border bg-surface text-text-secondary'
                  )}
                  data-testid={`deck-rendition-state-${rep.representationId}`}
                >
                  {state === 'growing' && <CircleDot size={9} aria-hidden="true" />}
                  {state === 'growing' && t('DETAIL.SHELL.FILES.RENDITIONS.STATE_GROWING')}
                  {state === 'stopped' && t('DETAIL.SHELL.FILES.RENDITIONS.STATE_STOPPED')}
                  {state === 'descriptive' && t('DETAIL.SHELL.FILES.RENDITIONS.STATE_DESCRIPTIVE')}
                  {state === 'removed' && t('DETAIL.SHELL.FILES.RENDITIONS.REMOVED')}
                  {state === 'descriptive' && rep.sourceRendition?.observedAt && (
                    <span className="font-normal">
                      {t('DETAIL.SHELL.FILES.RENDITIONS.AS_OF', {
                        time: formatDateTime(rep.sourceRendition.observedAt),
                      })}
                    </span>
                  )}
                </span>
              )}
              {renditionMarks?.covers !== undefined && (
                <span
                  className={clsx(
                    pillClass,
                    'normal-case',
                    renditionMarks.covers
                      ? 'border-primary/40 bg-primary/10 text-primary'
                      : 'border-border bg-surface text-text-tertiary'
                  )}
                  data-testid={`deck-rendition-covers-${rep.representationId}`}
                >
                  {renditionMarks.covers
                    ? t('DETAIL.SHELL.FILES.RENDITIONS.COVERS')
                    : t('DETAIL.SHELL.FILES.RENDITIONS.OUTSIDE')}
                </span>
              )}
              {renditionMarks?.madeFrom && (
                <span
                  className={clsx(
                    pillClass,
                    'border-primary/40 bg-primary/10 text-primary normal-case'
                  )}
                  data-testid={`deck-rendition-made-from-${rep.representationId}`}
                >
                  {t('DETAIL.SHELL.FILES.RENDITIONS.MADE_FROM')}
                </span>
              )}
              {extraPurposes.map((purpose) => (
                <span
                  key={purpose}
                  className={clsx(pillClass, 'border-primary/40 bg-primary/10 text-primary')}
                >
                  {humanizePurpose(purpose)}
                </span>
              ))}
              {isSourceOriginal && !originalChipIsRedundant && renderOriginalChip()}
              {archived && (
                <span
                  className={clsx(
                    pillClass,
                    storageTier === 'retrieved'
                      ? 'border-success/40 bg-success/10 text-success'
                      : storageTier === 'retrieving' || storageTier === 'queued'
                        ? 'border-warning/40 bg-warning/10 text-warning'
                        : 'border-border bg-surface text-text-tertiary'
                  )}
                  data-testid={`deck-tier-${rep.representationId}`}
                >
                  <Archive size={9} aria-hidden="true" />
                  {storageTier === 'queued'
                    ? t('DETAIL.SHELL.FILES.TIER_QUEUED', {
                        storageClass: queuedFor ?? '',
                      })
                    : t(`DETAIL.SHELL.FILES.TIER_${storageTier.toUpperCase()}`)}
                </span>
              )}
              {receiving && (
                <span
                  className={clsx(pillClass, 'border-warning/40 bg-warning/10 text-warning')}
                  title={t('DETAIL.SHELL.FILES.RECEIVING_HINT')}
                  data-testid="deck-receiving"
                >
                  <CloudUpload size={9} aria-hidden="true" />
                  {t('DETAIL.SHELL.FILES.RECEIVING')}
                </span>
              )}
              {clipWindow && (
                <span
                  className={clsx(
                    pillClass,
                    'border-border bg-surface text-text-secondary normal-case'
                  )}
                  title={t('DETAIL.SHELL.FILES.CLIP_WINDOW_TITLE', { window: clipWindow })}
                  data-testid={`deck-clip-${rep.representationId}`}
                >
                  <Scissors size={9} aria-hidden="true" />
                  {t('DETAIL.SHELL.FILES.CLIP_WINDOW', { window: clipWindow })}
                </span>
              )}
              {/* ▶ In player is identity, not detail — which representation you are
                currently watching has to be answerable without opening anything. */}
              {inPlayer && (
                <span
                  className={clsx(
                    pillClass,
                    'border-success/40 bg-success/10 text-success normal-case'
                  )}
                >
                  <Play size={9} aria-hidden="true" />
                  {t('DETAIL.SHELL.FILES.IN_PLAYER')}
                </span>
              )}
            </span>
          )}
        </button>
        {/* Beside the disclosure, not inside it: a button inside a button is invalid and
          would toggle the deck as well. Greyed out without assets:download. */}
        {showDownload && (
          <>
            <button
              type="button"
              onClick={() => downloadRep()}
              disabled={!canDownload}
              aria-label={t('DETAIL.SHELL.FILES.DOWNLOAD_REP', { name })}
              title={
                canDownload
                  ? t('DETAIL.SHELL.FILES.DOWNLOAD_REP', { name })
                  : t('DOWNLOADS.NO_PERMISSION')
              }
              data-testid={`deck-download-${rep.representationId}`}
              className={clsx(
                'mt-0.5 inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-md',
                'text-text-secondary hover:bg-surface hover:text-primary',
                'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary',
                'disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:bg-transparent disabled:hover:text-text-secondary'
              )}
            >
              <Download size={13} aria-hidden="true" />
            </button>
            {storageTier === 'offline' && (
              <button
                type="button"
                onClick={() => setRetrieveDialogOpen(true)}
                disabled={!canRetrieve}
                aria-label={t('DETAIL.SHELL.FILES.RETRIEVE', { name })}
                title={
                  canRetrieve
                    ? t('DETAIL.SHELL.FILES.RETRIEVE', { name })
                    : t('DETAIL.SHELL.FILES.RETRIEVE_NO_PERMISSION')
                }
                data-testid={`deck-retrieve-${rep.representationId}`}
                className={clsx(
                  'mt-0.5 inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-md',
                  'text-text-secondary hover:bg-surface hover:text-primary',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary',
                  'disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:bg-transparent disabled:hover:text-text-secondary'
                )}
              >
                <CloudDownload size={13} aria-hidden="true" />
              </button>
            )}
            {canTier && (
              <button
                type="button"
                onClick={() => setTierDialogOpen(true)}
                aria-label={t('DETAIL.SHELL.FILES.MOVE_TIER', { name })}
                title={t('DETAIL.SHELL.FILES.MOVE_TIER', { name })}
                data-testid={`deck-tier-action-${rep.representationId}`}
                className={clsx(
                  'mt-0.5 inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-md',
                  'text-text-secondary hover:bg-surface hover:text-primary',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
                )}
              >
                <Database size={13} aria-hidden="true" />
              </button>
            )}
          </>
        )}
      </div>
      {tierDialogOpen && (
        <StorageTierDialog
          isOpen
          onClose={() => setTierDialogOpen(false)}
          assetId={assetId}
          representationId={rep.representationId}
          subjectName={name}
          classes={storage?.tiering.classes}
        />
      )}
      {retrieveDialogOpen && (
        <RetrieveDialog
          isOpen
          onClose={() => setRetrieveDialogOpen(false)}
          assetId={assetId}
          representation={repStorage}
          subjectName={name}
        />
      )}

      {isOpen && (
        <div id={`version-deck-body-${rep.representationId}`}>
          {/* Human-facing technical values stay in the primary summary. Opaque
              identifiers and storage URIs are kept in the explicit disclosure
              below so they remain available without overwhelming the file card. */}
          {rendition && <RenditionDeckBody rep={rep} />}
          {!rendition && specs.length > 0 && (
            <dl className="mt-2 grid grid-cols-2 gap-x-4 gap-y-1 border-t border-border/60 pt-2">
              {specs.map(([key, value]) => (
                <div key={key} className="flex flex-col">
                  <dt className="text-[9px] font-semibold uppercase tracking-wide text-text-tertiary">
                    {key}
                  </dt>
                  <dd className="truncate text-[11px] text-text-secondary" title={value}>
                    {value}
                  </dd>
                </div>
              ))}
            </dl>
          )}

          {technicalShape && <TechnicalTable shape={technicalShape} />}

          <details className="mt-2 border-t border-border/60 pt-2 text-[11px]">
            <summary className="cursor-pointer rounded-sm font-semibold text-text-secondary hover:text-text focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary">
              {t('DETAIL.SHELL.FILES.TECHNICAL_DETAILS')}
            </summary>
            <dl className="mt-2 flex flex-col gap-2">
              <div>
                <dt className="text-[9px] font-semibold uppercase tracking-wide text-text-tertiary">
                  {t('DETAIL.SHELL.FILES.REPRESENTATION_ID')}
                </dt>
                <dd className="select-all break-all font-mono text-text-secondary">
                  {rep.representationId}
                </dd>
              </div>
              {allComponents.map((component) => (
                <div key={component.componentId} className="flex flex-col gap-1">
                  <div>
                    <dt className="text-[9px] font-semibold uppercase tracking-wide text-text-tertiary">
                      {t('DETAIL.SHELL.FILES.COMPONENT_ID')}
                    </dt>
                    <dd className="select-all break-all font-mono text-text-secondary">
                      {component.componentId}
                    </dd>
                  </div>
                  {byteLocations(component.locations).map((location) => (
                    <div key={location.locationId}>
                      <dt className="text-[9px] font-semibold uppercase tracking-wide text-text-tertiary">
                        {t('DETAIL.SHELL.FILES.LOCATION_URI')}
                      </dt>
                      <dd>
                        <LocationPath
                          uri={location.uri ?? ''}
                          objectVersionId={location.objectVersionId}
                        />
                      </dd>
                    </div>
                  ))}
                </div>
              ))}
            </dl>
          </details>

          {inspecting != null && (
            <div className="mt-2">
              <span className={clsx(pillClass, 'border-border bg-surface text-text-secondary')}>
                {t('DETAIL.SHELL.FILES.INSPECTING', {
                  label: labelById.get(inspecting) ?? inspecting,
                })}
              </span>
            </div>
          )}

          {/* ⧗ History fan */}
          {hasPotentialHistory && (
            <button
              type="button"
              onClick={() => setHistoryOpen((open) => !open)}
              aria-expanded={showHistory}
              className={clsx(
                'mt-2 flex w-full items-center gap-1.5 border-t border-border/60 pt-2 text-left',
                'text-[11px] font-semibold text-text-secondary hover:text-text',
                'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary rounded-sm'
              )}
            >
              <History size={11} aria-hidden="true" />
              {t('DETAIL.SHELL.FILES.VERSION_HISTORY')}
              {versionCount != null && (
                <span className="font-normal text-text-tertiary">
                  {t('DETAIL.SHELL.FILES.VERSION_COUNT', { count: versionCount })}
                </span>
              )}
              <ChevronRight
                size={11}
                aria-hidden="true"
                className={clsx(
                  'ml-auto transition-transform duration-150',
                  showHistory && 'rotate-90'
                )}
              />
            </button>
          )}
          {showHistory && (
            <div className="mt-1 flex flex-col">
              {historyLoading && (
                <span className="py-1 text-[11px] text-text-tertiary">{t('APP.LOADING')}</span>
              )}
              {history && fanRows.length === 0 && (
                <span className="py-1 text-[11px] text-text-tertiary">
                  {t('DETAIL.SHELL.FILES.NO_HISTORY')}
                </span>
              )}
              {history?.currentDetail?.lastSeenAt && (
                <span
                  className="py-1 text-[11px] text-text-tertiary"
                  data-testid="version-last-seen"
                >
                  {t('DETAIL.SHELL.FILES.LAST_SEEN', {
                    when: formatDateTime(history.currentDetail.lastSeenAt),
                  })}
                </span>
              )}
              {restoreRequest &&
                (restoreRequest.status === 'requested' || restoreRequest.status === 'failed') && (
                  <span
                    role="status"
                    data-testid="version-restore-status"
                    data-status={restoreRequest.status}
                    className={clsx(
                      'py-1 text-[11px]',
                      restoreRequest.status === 'failed' ? 'text-danger' : 'text-text-secondary'
                    )}
                  >
                    {t(
                      restoreRequest.status === 'failed'
                        ? 'DETAIL.SHELL.FILES.RESTORE_STATUS_FAILED'
                        : 'DETAIL.SHELL.FILES.RESTORE_STATUS_PENDING',
                      {
                        label: labelById.get(restoreRequest.versionId) ?? '',
                        when: formatDateTime(restoreRequest.failedAt ?? restoreRequest.requestedAt),
                      }
                    )}
                  </span>
                )}
              {fanRows.map((row) => {
                const restoredFromLabel = row.restoredFrom
                  ? labelById.get(row.restoredFrom)
                  : undefined;
                return (
                  <div
                    key={row.versionId}
                    data-testid={`version-row-${row.versionId}`}
                    data-current={row.current ? 'true' : undefined}
                    className="flex flex-wrap items-center gap-2 border-t border-border/40 py-1.5 text-[11px]"
                  >
                    <span
                      className="font-mono font-bold text-text"
                      title={
                        row.objectVersionId
                          ? t('DETAIL.SHELL.FILES.S3_VERSION_TITLE', { id: row.objectVersionId })
                          : undefined
                      }
                    >
                      {row.label}
                    </span>
                    {row.current && (
                      <span
                        className={clsx(pillClass, 'border-primary/40 bg-primary/10 text-primary')}
                        data-testid={`version-current-${row.versionId}`}
                      >
                        {t('DETAIL.SHELL.FILES.CURRENT_ROW')}
                      </span>
                    )}
                    <span className="truncate text-text-tertiary">
                      {versionNote(row, t)}
                      {row.createdByRunId && (
                        <span className="ml-1 font-mono">
                          · {t('DETAIL.SHELL.FILES.RUN', { run: row.createdByRunId.slice(-8) })}
                        </span>
                      )}
                    </span>
                    {restoredFromLabel && (
                      <span
                        className="shrink-0 text-text-tertiary"
                        data-testid={`version-restored-from-${row.versionId}`}
                      >
                        {t('DETAIL.SHELL.FILES.RESTORED_FROM', { label: restoredFromLabel })}
                      </span>
                    )}
                    {row.derivatives && row.derivatives.length > 0 && (
                      <span
                        className="shrink-0 text-text-tertiary"
                        data-testid={`version-derivatives-${row.versionId}`}
                        title={row.derivatives
                          .map((d) =>
                            t('DETAIL.SHELL.FILES.PRODUCED_ITEM', {
                              purpose: humanizePurpose(d.purposes[0] ?? ''),
                            })
                          )
                          .join('\n')}
                      >
                        {t('DETAIL.SHELL.FILES.PRODUCED', { count: row.derivatives.length })}
                      </span>
                    )}
                    {row.imported && (
                      <span
                        className={clsx(pillClass, 'border-border bg-surface text-text-tertiary')}
                        title={t('DETAIL.SHELL.FILES.IMPORTED_TITLE')}
                      >
                        {t('DETAIL.SHELL.FILES.IMPORTED')}
                      </span>
                    )}
                    {row.late && (
                      <span
                        className={clsx(pillClass, 'border-border bg-surface text-text-tertiary')}
                        title={t('DETAIL.SHELL.FILES.LATE_TITLE')}
                        data-testid={`version-late-${row.versionId}`}
                      >
                        {t('DETAIL.SHELL.FILES.LATE')}
                      </span>
                    )}
                    <span className="ml-auto flex items-center gap-1">
                      {row.restorable === false ? (
                        <span
                          className="text-[10px] text-text-tertiary"
                          data-testid={`version-unavailable-${row.versionId}`}
                          title={t(
                            row.removedAt
                              ? 'DETAIL.SHELL.FILES.VERSION_REMOVED_TITLE'
                              : 'DETAIL.SHELL.FILES.VERSION_OVERWRITTEN_TITLE'
                          )}
                        >
                          {t('DETAIL.SHELL.FILES.VERSION_UNAVAILABLE')}
                        </span>
                      ) : (
                        <>
                          <Button
                            variant="ghost"
                            size="sm"
                            aria-label={t('DETAIL.SHELL.FILES.PLAY_VERSION', { label: row.label })}
                            data-testid={`play-version-${row.versionId}`}
                            onPress={() =>
                              selectPlaybackFile({
                                assetId,
                                representationId: rep.representationId,
                                componentId: rep.components?.[0]?.componentId ?? '',
                                uri: '',
                                format: String(
                                  rep.components?.[0]?.format ?? rep.technical?.format ?? ''
                                ).toLowerCase(),
                                label: `${name} · ${row.label}`,
                                versionId: row.versionId,
                                purpose: shownPurpose ?? rep.purposes[0],
                              })
                            }
                            className="h-6 min-w-0 px-2 text-[10px]"
                          >
                            <Play size={10} aria-hidden="true" />
                          </Button>
                          <Button
                            variant="ghost"
                            size="sm"
                            isDisabled={!canDownload}
                            aria-label={t('DETAIL.SHELL.FILES.DOWNLOAD_VERSION', {
                              label: row.label,
                            })}
                            data-testid={`download-version-${row.versionId}`}
                            onPress={() =>
                              void download([
                                {
                                  assetId,
                                  representationId: rep.representationId,
                                  versionId: row.versionId,
                                },
                              ])
                            }
                            className="h-6 min-w-0 px-2 text-[10px]"
                          >
                            <Download size={10} aria-hidden="true" />
                          </Button>
                        </>
                      )}
                      <Button
                        variant="ghost"
                        size="sm"
                        onPress={() => setInspectedVersion(row.versionId)}
                        className="h-6 min-w-0 px-2 text-[10px]"
                      >
                        {t('DETAIL.SHELL.FILES.VIEW')}
                      </Button>
                      {canRestore &&
                        row.restorable !== false &&
                        !row.current &&
                        !(currentHash && row.contentHash === currentHash) && (
                          <Button
                            variant="ghost"
                            size="sm"
                            isDisabled={restoreMutation.isPending || restorePending}
                            aria-label={t('DETAIL.SHELL.FILES.RESTORE_VERSION', {
                              label: row.label,
                            })}
                            data-testid={`restore-version-${row.versionId}`}
                            onPress={() => setConfirmRow(row)}
                            className="h-6 min-w-0 px-2 text-[10px]"
                          >
                            <RotateCcw size={10} aria-hidden="true" />
                            {t('DETAIL.SHELL.FILES.RESTORE')}
                          </Button>
                        )}
                    </span>
                  </div>
                );
              })}
              <RestoreVersionDialog
                row={confirmRow}
                fileName={name}
                isPending={restoreMutation.isPending}
                onClose={() => setConfirmRow(null)}
                onConfirm={handleRestore}
              />
              {inspecting != null && (
                <InspectedSnapshot
                  rows={fanRows}
                  versionId={inspecting}
                  onClose={() => setInspectedVersion(null)}
                />
              )}
            </div>
          )}

          {/* 🗄 Files expander. A rendition's components are listed in its body. */}
          {!rendition && (rep.components?.length ?? 0) > 0 && (
            <>
              <button
                type="button"
                onClick={() => setFilesOpen((open) => !open)}
                aria-expanded={showFiles}
                className={clsx(
                  'mt-2 flex w-full items-center gap-1.5 border-t border-border/60 pt-2 text-left',
                  'text-[11px] font-semibold text-text-secondary hover:text-text',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary rounded-sm'
                )}
              >
                {t('DETAIL.SHELL.FILES.FILES_ROW', { count: rep.components?.length ?? 0 })}
                <ChevronRight
                  size={11}
                  aria-hidden="true"
                  className={clsx(
                    'ml-auto transition-transform duration-150',
                    showFiles && 'rotate-90'
                  )}
                />
              </button>
              {showFiles && (
                <div className="mt-1 flex flex-col gap-1">
                  {visibleComponents.map((comp) => {
                    const componentFocused = comp.componentId === focusedComponentId;
                    return (
                      <div
                        key={comp.componentId}
                        id={`component-row-${comp.componentId}`}
                        // Focusable only WHEN targeted: these rows are inert text, so
                        // adding every one to the tab order would bloat it for the
                        // keyboard users the deep link is meant to help.
                        ref={componentFocused ? componentRef : undefined}
                        tabIndex={componentFocused ? -1 : undefined}
                        aria-current={componentFocused ? 'true' : undefined}
                        data-testid={`component-row-${comp.componentId}`}
                        className={clsx(
                          'flex flex-col gap-0.5',
                          componentFocused &&
                            'rounded-md bg-primary/10 ring-1 ring-primary/40 px-1.5 -mx-1.5'
                        )}
                      >
                        {byteLocations(comp.locations).map((loc, index) => {
                          // Only managed bytes are playable: a connector location lives in a
                          // bucket the media distribution does not serve, so offering ▶ on
                          // one would hand the reader a 403. Archived bytes need a restore
                          // before they can be fetched at all.
                          const playable =
                            loc.origin === 'managed' &&
                            Boolean(managedObjectKey(loc.uri)) &&
                            loc.storageStatus !== 'archived';
                          const isLoaded =
                            selection?.componentId === comp.componentId &&
                            selection?.representationId === rep.representationId;
                          return (
                            <div
                              key={loc.locationId}
                              className="flex flex-col gap-0.5 border-t border-border/40 py-1 text-[11px]"
                            >
                              {/* Line 1 — provider · ⬥ primary · type / subtype · ▶ load */}
                              <div className="flex items-center gap-2">
                                <span className="font-semibold text-text-secondary">
                                  {(loc.provider ?? 's3').toUpperCase()}
                                </span>
                                {index === 0 && (
                                  <span
                                    className={clsx(
                                      pillClass,
                                      'border-primary/40 bg-primary/10 text-primary'
                                    )}
                                  >
                                    {t('DETAIL.SHELL.FILES.PRIMARY')}
                                  </span>
                                )}
                                <span className="min-w-0 truncate text-text-secondary">
                                  {comp.kind ?? t('DETAIL.SHELL.FILES.FILE_KIND')}
                                </span>
                                {comp.format && (
                                  <span
                                    className={clsx(
                                      pillClass,
                                      'border-border bg-surface text-text-tertiary'
                                    )}
                                  >
                                    {comp.format}
                                  </span>
                                )}
                                {playable && (
                                  <button
                                    type="button"
                                    onClick={() =>
                                      selectPlaybackFile(
                                        isLoaded
                                          ? null
                                          : {
                                              assetId,
                                              representationId: rep.representationId,
                                              componentId: comp.componentId,
                                              uri: loc.uri ?? '',
                                              format: (comp.format ?? '').toLowerCase(),
                                              label: `${name}${comp.kind ? ` · ${comp.kind}` : ''}`,
                                            }
                                      )
                                    }
                                    aria-pressed={isLoaded}
                                    data-testid={`play-component-${comp.componentId}`}
                                    title={
                                      isLoaded
                                        ? t('DETAIL.SHELL.FILES.PLAY_STOP_TITLE')
                                        : t('DETAIL.SHELL.FILES.PLAY_TITLE')
                                    }
                                    className={clsx(
                                      'ml-auto inline-flex shrink-0 items-center gap-1 rounded-full border',
                                      'px-1.5 py-0.5 text-[9px] font-extrabold uppercase',
                                      'transition-colors duration-150',
                                      isLoaded
                                        ? 'border-primary bg-primary/15 text-primary'
                                        : 'border-border bg-surface text-text-secondary hover:border-primary/60 hover:text-primary'
                                    )}
                                  >
                                    <Play size={9} aria-hidden="true" />
                                    {isLoaded
                                      ? t('DETAIL.SHELL.FILES.PLAYING')
                                      : t('DETAIL.SHELL.FILES.PLAY')}
                                  </button>
                                )}
                                {index === 0 && (rep.components?.length ?? 0) > 1 && (
                                  <button
                                    type="button"
                                    onClick={() => downloadRep(comp.componentId)}
                                    disabled={!canDownload}
                                    aria-label={t('DETAIL.SHELL.FILES.DOWNLOAD_COMPONENT')}
                                    title={
                                      canDownload
                                        ? t('DETAIL.SHELL.FILES.DOWNLOAD_COMPONENT')
                                        : t('DOWNLOADS.NO_PERMISSION')
                                    }
                                    data-testid={`download-component-${comp.componentId}`}
                                    className={clsx(
                                      !playable && 'ml-auto',
                                      'inline-flex shrink-0 items-center rounded-full border border-border bg-surface',
                                      'px-1.5 py-0.5 text-text-secondary hover:border-primary/60 hover:text-primary',
                                      'disabled:cursor-not-allowed disabled:opacity-40'
                                    )}
                                  >
                                    <Download size={9} aria-hidden="true" />
                                  </button>
                                )}
                              </div>
                              {loc.storageStatus === RECEIVING_STORAGE_STATUS && (
                                <div
                                  className="flex items-center gap-1 text-[9px] text-warning"
                                  data-testid={`location-receiving-${loc.locationId}`}
                                >
                                  <CloudUpload size={9} aria-hidden="true" />
                                  {t('DETAIL.SHELL.FILES.RECEIVING_HINT')}
                                </div>
                              )}
                              {loc.storageClass && (
                                <div className="text-[9px] text-text-tertiary">
                                  {loc.storageClass}
                                </div>
                              )}
                            </div>
                          );
                        })}
                        {/* The Original: where the file lives in the system it was copied
                            from. A record only: it has no play, download or tier control. */}
                        {(comp.externalLocations ?? []).map((original) => (
                          <OriginalLocation key={original.locationId} location={original} />
                        ))}
                      </div>
                    );
                  })}
                  {componentsAreCapped && (
                    <button
                      type="button"
                      onClick={() => setShowAllComponents(!componentsUncapped)}
                      aria-expanded={componentsUncapped}
                      className={clsx(
                        'mt-0.5 self-start rounded-full border border-border bg-surface-raised-bg',
                        'px-2 py-0.5 text-[9px] font-extrabold text-text',
                        'transition-colors duration-150 hover:border-primary/60 hover:text-primary',
                        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
                      )}
                      data-testid="more-components-pill"
                    >
                      {componentsUncapped
                        ? t('DETAIL.SHELL.FILES.FEWER_FILES_PILL')
                        : t('DETAIL.SHELL.FILES.MORE_FILES_PILL', {
                            count: hiddenComponentCount,
                          })}
                    </button>
                  )}
                </div>
              )}
            </>
          )}
        </div>
      )}
    </section>
  );
});

/**
 * One file location: the FULL S3 URI, wrapped, with a copy button.
 *
 * It used to be a single truncated line with the path on hover. A derived key is
 * ~130 characters (`s3://{bucket}/tenant/{t}/assets/{a}/representations/{rep}/v1/proxy.mp4`)
 * and the rail is ~320px, so truncation hid the part that identifies the object —
 * the representation folder and the filename — and left the reader hovering to
 * read a value they came here specifically to read. Wrapping shows all of it, and
 * once it is visible the next thing anyone wants is to copy it, which is fiddly
 * to select by hand across wrapped lines.
 */
function LocationPath({ uri, objectVersionId }: { uri: string; objectVersionId?: string | null }) {
  const { t } = useI18n(['assets', 'common']);
  const [copied, setCopied] = useState(false);

  const handleCopy = useCallback(async () => {
    if (!uri) return;
    try {
      await navigator.clipboard.writeText(uri);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch (error) {
      logger.warn('[VersionDeck] failed to copy location uri', {
        error: error instanceof Error ? error.message : String(error),
      });
    }
  }, [uri]);

  // A package representation can carry 20+ locations, and "Copy" 24 times over
  // gives a screen-reader user no way to tell the buttons apart. The filename is
  // the shortest thing that distinguishes them.
  const fileName = uri.split('/').filter(Boolean).pop() ?? uri;
  const copyLabel = `${t('common:ACTIONS.COPY')} ${fileName}`;

  return (
    <div className="flex min-w-0 flex-1 items-start gap-1">
      {/* `break-all`, not `break-words`: an S3 key has no spaces, so only
          character-level breaking will wrap it at all. `select-all` makes a
          click-drag-free copy possible for anyone who prefers the keyboard. */}
      <span
        className="min-w-0 flex-1 select-all break-all font-mono text-[10px] leading-snug text-text-tertiary"
        title={
          objectVersionId
            ? t('DETAIL.SHELL.FILES.S3_VERSION_TITLE', { id: objectVersionId })
            : undefined
        }
      >
        {uri}
      </span>
      <Button
        variant="ghost"
        size="sm"
        onPress={handleCopy}
        aria-label={copied ? t('common:STATUS.COPIED') : copyLabel}
        className={clsx(
          'h-6 shrink-0 gap-1 px-1.5 text-[10px]',
          copied ? 'text-success' : 'text-text-tertiary hover:text-primary'
        )}
        data-testid="copy-location-uri"
      >
        {copied ? <Check size={11} aria-hidden="true" /> : <Copy size={11} aria-hidden="true" />}
        {copied ? t('common:STATUS.COPIED') : t('DETAIL.SHELL.FILES.COPY_URI')}
      </Button>
    </div>
  );
}

/** Read-only snapshot spec for an inspected historical version. */
function InspectedSnapshot({
  rows,
  versionId,
  onClose,
}: {
  rows: RepresentationVersion[];
  versionId: string;
  onClose: () => void;
}) {
  const { t } = useI18n(['assets']);
  const technicalFormats = useNamespaceFormats(TECHNICAL_PREFIX);
  const snapshot = rows.find((r) => r.versionId === versionId);
  if (!snapshot) return null;
  const specs = specEntries(snapshot.technical, [], [technicalFormats]);
  return (
    <div className="mt-1 rounded-lg border border-border/60 bg-surface/40 px-2.5 py-2">
      <div className="flex items-center gap-2 text-[10px] font-bold text-text-secondary">
        {t('DETAIL.SHELL.FILES.SNAPSHOT_CHIP', { label: snapshot.label })}
        <Button
          variant="ghost"
          size="sm"
          onPress={onClose}
          className="ml-auto h-5 min-w-0 px-1.5 text-[10px]"
        >
          {t('DETAIL.SHELL.FILES.CLOSE')}
        </Button>
      </div>
      {specs.length > 0 && (
        <dl className="mt-1.5 grid grid-cols-2 gap-x-4 gap-y-1">
          {specs.map(([key, value]) => (
            <div key={key} className="flex flex-col">
              <dt className="text-[9px] font-semibold uppercase tracking-wide text-text-tertiary">
                {key}
              </dt>
              <dd className="truncate text-[11px] text-text-secondary">{value}</dd>
            </div>
          ))}
        </dl>
      )}
      {snapshot.sizeBytes != null && (
        <p className="mt-1 text-[10px] text-text-tertiary">{formatFileSize(snapshot.sizeBytes)}</p>
      )}
    </div>
  );
}

/**
 * Confirms a restore. Restoring writes a new version and, under a retention limit,
 * can prune the oldest one, so it is a deliberate second step rather than one press
 * (or one Enter from the keyboard). Focus rests on Cancel, and Escape cancels.
 */
function RestoreVersionDialog({
  row,
  fileName,
  isPending,
  onClose,
  onConfirm,
}: {
  row: RepresentationVersion | null;
  fileName: string;
  isPending: boolean;
  onClose: () => void;
  onConfirm: (row: RepresentationVersion) => void;
}) {
  const { t } = useI18n(['assets', 'common']);
  return (
    <Dialog
      isOpen={row != null}
      onClose={onClose}
      size="sm"
      aria-label={
        row ? t('DETAIL.SHELL.FILES.RESTORE_CONFIRM_TITLE', { label: row.label }) : undefined
      }
    >
      {row && (
        <div className="flex flex-col gap-3" data-testid="restore-version-dialog">
          <h2 className="text-base font-semibold text-text">
            {t('DETAIL.SHELL.FILES.RESTORE_CONFIRM_TITLE', { label: row.label })}
          </h2>
          <p className="text-sm text-text-secondary">
            {t('DETAIL.SHELL.FILES.RESTORE_CONFIRM_BODY', { label: row.label, name: fileName })}
          </p>
          <footer className="flex justify-end gap-2">
            <Button autoFocus size="sm" variant="secondary" onPress={onClose}>
              {t('common:ACTIONS.CANCEL')}
            </Button>
            <Button
              size="sm"
              variant="primary"
              isDisabled={isPending}
              data-testid="restore-version-confirm"
              onPress={() => onConfirm(row)}
            >
              {t('DETAIL.SHELL.FILES.RESTORE_CONFIRM', { label: row.label })}
            </Button>
          </footer>
        </div>
      )}
    </Dialog>
  );
}
