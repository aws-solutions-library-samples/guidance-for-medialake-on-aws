/**
 * Keeping a generated artifact — the action row on a generated-media card.
 *
 * A generated artifact is NOT an asset. It has no id, no catalogue entry, and it
 * expires with its working bucket. This row is how it stops being a working
 * artifact and becomes a library asset.
 *
 * **Why not the shared card action registry.** `cards/actions/registry` exists for
 * assets: `favorite`, `download`, `share`, `delete` and `open` all address an asset
 * id, and the `agent` context deliberately exposes `open` alone and runs outside
 * `full` interaction mode, so chat cards show no action bar at all. Putting save
 * there would mean teaching every asset action to tolerate a card with no asset id,
 * to buy a bar the chat card does not otherwise want. Save belongs to the chat
 * surface until the artifact is an asset; after that the asset's own surface owns it.
 *
 * **Why the result is a poll.** The save is a tagged copy into the connector-watched
 * intake bucket, and the connector registers the asset afterwards — which is what
 * makes the default pipelines run and the saved media get a proxy, a thumbnail and
 * embeddings like any upload. So there is no asset id to return synchronously. The
 * route says so, and this polls `assets/by-location` for the key it just wrote,
 * reusing the same bounded-deadline shape `ChatPendingMediaCard` uses for slow video.
 *
 * **The four intents differ in what they claim, not in how they are saved.** All four
 * are the same tagged copy; the object tags tell the registration core what to do
 * with the landed bytes:
 *
 * - `new_asset` — a new asset. No source named.
 * - `derivative_of` — the content was altered. A new asset, plus a `DERIVED_FROM`
 *   edge written here once the asset exists, because the core mints the asset and
 *   knows nothing about the relationship.
 * - `representation_of` — byte-identical, different container. NOT a new asset: the
 *   `medialake-asset-id` tag resolves to an additive representation on the source.
 * - `version_of` — the next version of a chosen representation, declared as the
 *   save's intent. Needs a representation picked, so this fetches the
 *   source asset's tree rather than guessing.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  BookmarkIcon,
  CheckIcon,
  GitBranchIcon,
  LayersIcon,
  Loader2Icon,
  HistoryIcon,
} from 'lucide-react';

import { api } from '@/shared/api';
import { useI18n } from '@/i18n';

import { InAppLink } from '@/shared/components/navigation';
import type { GeneratedMedia } from './ChatAssetCard';

/** What the save claims about the landed bytes. */
type SaveIntent = 'new_asset' | 'derivative_of' | 'representation_of' | 'version_of';

interface SavedLocation {
  bucket: string;
  key: string;
  /** The storage root the asset service addresses the object by, with `key`. */
  rootId: string;
}

/** One choosable target for a version save. */
interface RepresentationChoice {
  representationId: string;
  label: string;
}

/** How long to wait for the connector to register the object. */
const REGISTRATION_DEADLINE_MS = 90 * 1000;
const POLL_INTERVAL_MS = 3000;

type Phase =
  | { kind: 'idle' }
  // Choosing which representation a version save extends. Its own phase because
  // there is nothing to save until the question is answered.
  | { kind: 'choosing'; options: RepresentationChoice[] | null; error?: string }
  | { kind: 'saving' }
  | { kind: 'registering'; location: SavedLocation; intent: SaveIntent }
  | { kind: 'registered'; assetId: string; linked: boolean }
  | { kind: 'held' }
  | { kind: 'failed'; message: string };

export function GeneratedMediaSaveRow({
  media,
  sourceAssetIds,
}: {
  media: GeneratedMedia;
  /**
   * The assets the generation declared it was made from, primary source first.
   *
   * Several are legitimate for a derivative — a composite of two images, or a
   * prompt built by describing three — and each earns its own `DERIVED_FROM`
   * edge. The single-target intents need exactly one and are hidden otherwise:
   * "a representation of these three assets" is not a well-formed claim.
   */
  sourceAssetIds?: readonly string[];
}) {
  const { t } = useI18n(['chat']);
  const [phase, setPhase] = useState<Phase>({ kind: 'idle' });
  const cancelled = useRef(false);

  const sources = useMemo(() => sourceAssetIds ?? [], [sourceAssetIds]);
  const hasSource = sources.length > 0;
  // The single-target intents claim the object IS, or extends, one asset, so they
  // are only offerable when exactly one source is named. The backend refuses them
  // with several regardless.
  const singleSource = sources.length === 1 ? sources[0] : undefined;

  useEffect(
    () => () => {
      cancelled.current = true;
    },
    []
  );

  const save = useCallback(
    async (intent: SaveIntent, representationId?: string) => {
      if (!media.jobId) return;
      setPhase({ kind: 'saving' });
      try {
        const response = await api.post<{
          data?: { saved?: SavedLocation[] };
        }>(`models/jobs/${media.jobId}/save`, {
          intent,
          owner: 'shared',
          ...(intent !== 'new_asset' && sources.length > 0 ? { sourceAssetIds: [...sources] } : {}),
          ...(intent === 'version_of' && representationId ? { representationId } : {}),
        });
        const location = response?.data?.saved?.[0];
        if (cancelled.current) return;
        if (!location?.rootId || !location?.key) {
          // The copy succeeded but said nothing about where. Claiming
          // success with nothing to link to would be worse than saying so.
          setPhase({
            kind: 'failed',
            message: t('chat:SAVE.NO_LOCATION', {
              defaultValue: 'Saved, but the destination was not reported.',
            }),
          });
          return;
        }
        setPhase({ kind: 'registering', location, intent });
      } catch (error) {
        if (cancelled.current) return;
        setPhase({
          kind: 'failed',
          message:
            error instanceof Error && error.message
              ? error.message
              : t('chat:SAVE.FAILED', { defaultValue: 'The save failed.' }),
        });
      }
    },
    [media.jobId, sources, t]
  );

  // Load the source asset's representations so a version save can name one. Kept
  // out of `save` because the question has to be answered BEFORE anything is copied
  // — a save that landed bytes and then failed to pick a target would leave an
  // unattached object that looks deliberate.
  const beginVersionSave = useCallback(async () => {
    if (!singleSource) return;
    setPhase({ kind: 'choosing', options: null });
    try {
      const response = await api.get<{
        data?: {
          representations?: {
            representation_id?: string;
            representationId?: string;
            purposes?: string[];
          }[];
        };
      }>(`assets/${encodeURIComponent(singleSource)}?include=representations`);
      if (cancelled.current) return;
      const options = (response?.data?.representations ?? [])
        .map((rep) => {
          const id = rep.representationId ?? rep.representation_id ?? '';
          return {
            representationId: id,
            // The purpose, not the id: a representation id is a random stub and a
            // user choosing between "proxy/viewing" and "source/original" is
            // choosing between those, not between two hex strings.
            label: rep.purposes?.length ? rep.purposes.join(', ') : id,
          };
        })
        .filter((rep) => rep.representationId);
      if (options.length === 0) {
        setPhase({
          kind: 'choosing',
          options: [],
          error: t('chat:SAVE.NO_REPRESENTATIONS', {
            defaultValue: 'That asset has no representation to version.',
          }),
        });
        return;
      }
      setPhase({ kind: 'choosing', options });
    } catch {
      if (cancelled.current) return;
      setPhase({
        kind: 'choosing',
        options: [],
        error: t('chat:SAVE.REPRESENTATIONS_FAILED', {
          defaultValue: 'Could not read that asset’s representations.',
        }),
      });
    }
  }, [singleSource, t]);

  // Poll for the asset the connector registers from the object just written, then
  // write the DERIVED_FROM edge if this was a derivative.
  useEffect(() => {
    if (phase.kind !== 'registering') return;
    const { rootId, key } = phase.location;
    const intent = phase.intent;
    const deadline = Date.now() + REGISTRATION_DEADLINE_MS;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let stopped = false;

    const link = async (assetId: string): Promise<boolean> => {
      // Only a derivative needs one. `representation_of` and `version_of` attach to
      // the source asset itself, so there is no second asset to relate; `new_asset`
      // has no source at all.
      if (intent !== 'derivative_of') return false;
      // One edge per source: a derivative composited from two assets derives from
      // both, and linking only the first would record half its provenance. The
      // saved asset is skipped if it somehow appears among its own sources — an
      // asset cannot derive from itself.
      const targets = sources.filter((id) => id !== assetId);
      if (targets.length === 0) return false;
      const results = await Promise.all(
        targets.map(async (targetAssetId) => {
          try {
            await api.post(`assets/${encodeURIComponent(assetId)}/relationships`, {
              targetAssetId,
              type: 'DERIVED_FROM',
            });
            return true;
          } catch {
            // The asset exists and is usable; only this link is missing. Reporting
            // a failed save would be wrong, and silently claiming a link that is
            // not there would be worse.
            return false;
          }
        })
      );
      // Every source must have linked before the card claims the result is linked;
      // a partial set is a half-recorded lineage and saying "linked" would hide it.
      return results.length > 0 && results.every(Boolean);
    };

    const poll = async () => {
      if (stopped || cancelled.current) return;
      try {
        const response = await api.get<{
          data?: { assetId?: string | null; pendingReview?: boolean };
        }>(
          `assets/by-location?rootId=${encodeURIComponent(rootId)}&key=${encodeURIComponent(key)}`
        );
        const data = response?.data;
        if (stopped || cancelled.current) return;
        if (data?.pendingReview) {
          // The intake matched an existing asset and is quarantined for
          // duplicate review. Not a failure and not a success — there is
          // deliberately no asset yet, and a spinner would misdescribe it.
          setPhase({ kind: 'held' });
          return;
        }
        if (data?.assetId) {
          const assetId = data.assetId;
          const linked = await link(assetId);
          if (stopped || cancelled.current) return;
          setPhase({ kind: 'registered', assetId, linked });
          return;
        }
      } catch {
        // A 404 is the EXPECTED answer until the connector registers the
        // object. Treating it as failure would report every save as broken.
      }
      if (Date.now() >= deadline) {
        setPhase({
          kind: 'failed',
          message: t('chat:SAVE.STILL_REGISTERING', {
            defaultValue:
              'Saved. It is still being registered — it will appear in the library shortly.',
          }),
        });
        return;
      }
      timer = setTimeout(poll, POLL_INTERVAL_MS);
    };

    timer = setTimeout(poll, POLL_INTERVAL_MS);
    return () => {
      stopped = true;
      if (timer) clearTimeout(timer);
    };
  }, [phase, sources, t]);

  // No job id means no address to save against — the route is keyed on it. The row
  // is hidden rather than disabled: an always-dead button on every card reads as a
  // broken feature.
  if (!media.jobId) return null;

  if (phase.kind === 'registered') {
    return (
      <div className="mt-1 flex items-center gap-1.5 text-[11px] text-[var(--color-text-secondary)]">
        <CheckIcon className="h-3 w-3 text-[var(--color-success)]" aria-hidden />
        {/* A plain href, as the lineage explorer uses: this is a
                    cross-feature navigation and the transcript has no router
                    context assumption to preserve. */}
        <InAppLink
          href={`/assets/${encodeURIComponent(phase.assetId)}`}
          className="underline hover:text-[var(--color-text-primary)]"
        >
          {phase.linked
            ? t('chat:SAVE.OPEN_LINKED_ASSET', { defaultValue: 'Saved and linked — open asset' })
            : t('chat:SAVE.OPEN_ASSET', { defaultValue: 'Saved — open asset' })}
        </InAppLink>
      </div>
    );
  }

  if (phase.kind === 'held') {
    return (
      <div className="mt-1 text-[11px] text-[var(--color-text-tertiary)]">
        {t('chat:SAVE.PENDING_REVIEW', {
          defaultValue: 'Saved — held for duplicate review.',
        })}
      </div>
    );
  }

  if (phase.kind === 'failed') {
    return (
      <div className="mt-1 text-[11px] text-[var(--color-text-tertiary)]">{phase.message}</div>
    );
  }

  if (phase.kind === 'saving' || phase.kind === 'registering') {
    return (
      <div className="mt-1 flex items-center gap-1.5 text-[11px] text-[var(--color-text-tertiary)]">
        <Loader2Icon className="h-3 w-3 animate-spin" aria-hidden />
        {phase.kind === 'saving'
          ? t('chat:SAVE.SAVING', { defaultValue: 'Saving…' })
          : t('chat:SAVE.REGISTERING', { defaultValue: 'Registering…' })}
      </div>
    );
  }

  if (phase.kind === 'choosing') {
    if (phase.error) {
      return (
        <div className="mt-1 text-[11px] text-[var(--color-text-tertiary)]">{phase.error}</div>
      );
    }
    if (!phase.options) {
      return (
        <div className="mt-1 flex items-center gap-1.5 text-[11px] text-[var(--color-text-tertiary)]">
          <Loader2Icon className="h-3 w-3 animate-spin" aria-hidden />
          {t('chat:SAVE.LOADING_REPRESENTATIONS', { defaultValue: 'Reading representations…' })}
        </div>
      );
    }
    return (
      <div className="mt-1 flex flex-col gap-0.5">
        <span className="text-[10px] uppercase tracking-wide text-[var(--color-text-tertiary)]">
          {t('chat:SAVE.PICK_REPRESENTATION', { defaultValue: 'Version which representation?' })}
        </span>
        {phase.options.map((option) => (
          <button
            key={option.representationId}
            type="button"
            onClick={() => void save('version_of', option.representationId)}
            className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-left text-[11px] text-[var(--color-text-secondary)] hover:bg-[var(--color-surface-variant)] hover:text-[var(--color-text-primary)]"
          >
            <HistoryIcon className="h-3 w-3 shrink-0" aria-hidden />
            {/* States its own effect: the save becomes a new version of this one. */}
            {t('chat:SAVE.REPRESENTATION_OPTION', {
              defaultValue: '{{label}} → new version',
              label: option.label,
            })}
          </button>
        ))}
        <button
          type="button"
          onClick={() => setPhase({ kind: 'idle' })}
          className="self-start rounded px-1.5 py-0.5 text-[11px] text-[var(--color-text-tertiary)] hover:text-[var(--color-text-primary)]"
        >
          {t('chat:SAVE.CANCEL', { defaultValue: 'Cancel' })}
        </button>
      </div>
    );
  }

  return (
    <div className="mt-1 flex flex-wrap items-center gap-1">
      {/* When the generation HAS a known source, the default save records it.
          `new_asset` refuses a source by design, so making it the obvious action
          here meant the obvious action silently discarded the provenance — and
          "net-new" is a false description of media made from an existing asset.
          Saving unlinked stays available, just not as the default. */}
      <button
        type="button"
        onClick={() => void save(hasSource ? 'derivative_of' : 'new_asset')}
        title={
          hasSource
            ? t('chat:SAVE.AS_DERIVATIVE_HINT', {
                defaultValue: 'Save as a new asset linked to the one it was made from',
              })
            : undefined
        }
        className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px] text-[var(--color-text-secondary)] hover:bg-[var(--color-surface-variant)] hover:text-[var(--color-text-primary)]"
      >
        {hasSource ? (
          <GitBranchIcon className="h-3 w-3" aria-hidden />
        ) : (
          <BookmarkIcon className="h-3 w-3" aria-hidden />
        )}
        {hasSource
          ? sources.length > 1
            ? t('chat:SAVE.KEEP_LINKED_MANY', {
                defaultValue: 'Save to library (linked to {{count}})',
                count: sources.length,
              })
            : t('chat:SAVE.KEEP_LINKED', { defaultValue: 'Save to library (linked)' })
          : t('chat:SAVE.KEEP', { defaultValue: 'Save to library' })}
      </button>
      {/* The source-bearing intents appear only when a source is known. Each is
          malformed without one, and the route refuses them — offering an action
          that cannot succeed is worse than not offering it. */}
      {hasSource ? (
        <>
          {/* Both of these claim the object IS, or extends, ONE asset, so they are
              offered only when exactly one source is named. With several there is
              no way to choose between them without guessing, and the route refuses
              the request anyway. `derivative_of` above handles the many case. */}
          {singleSource ? (
            <>
              <button
                type="button"
                onClick={() => void save('representation_of')}
                title={t('chat:SAVE.AS_REPRESENTATION_HINT', {
                  defaultValue:
                    'Same content in another container — added to the existing asset, not a new one',
                })}
                className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px] text-[var(--color-text-secondary)] hover:bg-[var(--color-surface-variant)] hover:text-[var(--color-text-primary)]"
              >
                <LayersIcon className="h-3 w-3" aria-hidden />
                {t('chat:SAVE.AS_REPRESENTATION', { defaultValue: 'Add as representation' })}
              </button>
              <button
                type="button"
                onClick={() => void beginVersionSave()}
                title={t('chat:SAVE.AS_VERSION_HINT', {
                  defaultValue: 'A new version of one representation — the previous one is kept',
                })}
                className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px] text-[var(--color-text-secondary)] hover:bg-[var(--color-surface-variant)] hover:text-[var(--color-text-primary)]"
              >
                <HistoryIcon className="h-3 w-3" aria-hidden />
                {t('chat:SAVE.AS_VERSION', { defaultValue: 'Save as version' })}
              </button>
            </>
          ) : null}
          {/* Explicitly unlinked, for media that happens to have been produced from
              an asset but is not meaningfully derived from it. Named so the choice
              is visible rather than implied by the absence of a link. */}
          <button
            type="button"
            onClick={() => void save('new_asset')}
            title={t('chat:SAVE.UNLINKED_HINT', {
              defaultValue: 'Save without recording what it was made from',
            })}
            className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px] text-[var(--color-text-tertiary)] hover:bg-[var(--color-surface-variant)] hover:text-[var(--color-text-primary)]"
          >
            <BookmarkIcon className="h-3 w-3" aria-hidden />
            {t('chat:SAVE.UNLINKED', { defaultValue: 'Save unlinked' })}
          </button>
        </>
      ) : null}
    </div>
  );
}
