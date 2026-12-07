/**
 * Inline asset card for the chat transcript.
 *
 * Reuses the shared `CompactAssetCard` — the same family the dashboard widgets,
 * entity pages and search results render — rather than growing a chat-specific
 * media component. A user who has seen an asset anywhere else in Media Lake
 * recognises it here, and the card's thumbnail ladder, media-type handling,
 * hover chrome and action menu come along for free.
 *
 * Why a card is needed at all: the agent can analyse an asset and describe it in
 * prose, but until this existed the transcript contained NO media element — the
 * user read a description of an image they could not see, which is the wrong
 * outcome for an asset manager.
 *
 * The thumbnail is the unsigned `/media/thumb/*` path on the media CloudFront
 * plane, resolved by the browser with the user's own tenant media cookie. That is
 * deliberately NOT the presigned URL the Models Service mints for providers: a
 * provider fetches server-side with no cookie, the browser has one, and using a
 * presigned URL here would put a short-lived credential into the transcript.
 */
import { useEffect, useMemo, useState } from 'react';

import { CompactAssetCard, CardConfigProvider } from '@/shared/components/cards';
import type { AssetCardData } from '@/shared/components/cards';
// From the query module, not the barrel: the shell mounts the chat panel on
// every page, and a barrel import here made the whole asset-detail UI (and,
// through its entities tab, the entity view renderer) load with the shell.
import { useAsset } from '@/features/asset-detail/api/queries';
import { api } from '@/shared/api';
import { useI18n } from '@/i18n';

import { isPresignedUrlExpired } from '../utils/presignedUrl';

import { GeneratedMediaSaveRow } from './GeneratedMediaSaveRow';

/**
 * One width for every card in the transcript.
 *
 * `CompactAssetCard` is fluid — `w-full min-w-[120px]` — so whatever wraps it
 * decides its size, and its media area is a landscape box that scales with that
 * width. Capping with `max-w` inside a wrapping flex row made each card size to
 * its own content instead, so an asset with a long filename came out visibly
 * wider than one labelled "Generated video".
 *
 * An explicit width rather than `w-full`, because every ancestor here is
 * content-sized: the assistant bubble is `max-w-[80%]` with `items-start`, so
 * `w-full` resolves against the width the surrounding text happened to need and
 * collapses the card instead of filling anything.
 *
 * 240px is close to the most this can be without changing that bubble cap — the
 * bubble tops out near 309px in a 420px panel and the card sits about 60px inside
 * it. `max-w-full` keeps it from overflowing a narrower panel.
 */
export const CHAT_CARD_WIDTH = 'w-[240px] max-w-full';

/**
 * Card configuration for the transcript.
 *
 * `sizeMode="fixed"` deliberately: the default is user-adjustable and reads the
 * card preferences store, which is driven by the appearance control on the assets
 * page. A transcript is not a browsing grid — its cards should not resize because
 * someone changed how they like their asset list, and two cards rendered from
 * different code paths must not be able to disagree.
 */
export function ChatCardConfig({ children }: { children: React.ReactNode }) {
  return (
    <CardConfigProvider screenContext="agent" sizeMode="fixed">
      {children}
    </CardConfigProvider>
  );
}

/**
 * Map the asset-detail read onto the card's data shape.
 *
 * Reads the TRANSFORMED field names, not the raw API ones. `useAsset` runs
 * `transformApiAsset`, which renames `title` -> `name` and `thumbnailPath` ->
 * `thumbnailUrl` and derives `type` through ASSET_TYPE_MAP. Reading the raw names
 * here produced a card that rendered — with a generic file placeholder and the
 * raw asset id as its label, because every field silently missed.
 */
function toCardData(id: string, asset: Record<string, unknown> | undefined): AssetCardData {
  const get = (key: string): string | undefined => {
    const value = asset?.[key];
    return typeof value === 'string' && value.length > 0 ? value : undefined;
  };
  // `type` is already the card's own AssetType union after the transform.
  const type = (get('type') ?? 'unknown') as AssetCardData['type'];
  return {
    id,
    // Fall back to the id rather than rendering an empty label: a card with no
    // caption reads as a broken image.
    filename: get('name') ?? id,
    fileType: type !== 'unknown' ? type.charAt(0).toUpperCase() + type.slice(1) : 'File',
    dateCreated: get('createdAt') ?? '',
    dateModified: get('updatedAt') ?? '',
    type,
    thumbnail: get('thumbnailUrl'),
  };
}

export { toCardData as __toCardData };

export function ChatAssetCard({ assetId }: { assetId: string }) {
  const { t } = useI18n(['chat']);
  const { data, isLoading, isError } = useAsset(assetId);
  const cardData = useMemo(
    () => toCardData(assetId, data as unknown as Record<string, unknown> | undefined),
    [assetId, data]
  );

  // Nothing at all while loading, rather than a skeleton: the card appears
  // mid-transcript and a placeholder that then resizes shifts the text the user
  // is reading.
  if (isLoading) return null;
  // An asset the user cannot see is worse than no card, but silence hides a
  // real failure — so name it compactly and keep the id for support.
  if (isError || !data) {
    return (
      <div className="my-2 text-xs text-[var(--color-text-tertiary)]">
        {t('chat:HISTORY.ASSET_LOAD_FAILED', {
          assetId,
          defaultValue: 'Asset {{assetId}} could not be loaded.',
        })}
      </div>
    );
  }

  return (
    // 'agent' already exists in CardScreenContext — this surface was
    // anticipated by the card system, so orientation and field defaults come
    // from there rather than being chosen here.
    <div className={`my-1 ${CHAT_CARD_WIDTH}`}>
      <ChatCardConfig>
        <CompactAssetCard data={cardData} showLabel />
      </ChatCardConfig>
    </div>
  );
}

/**
 * A generated media output named by a tool result.
 *
 * `url` is short-lived and minted per read of the job.
 */
export interface GeneratedMedia {
  url: string;
  contentType?: string;
  sizeBytes?: number;
  /**
   * The artifact's S3 key.
   *
   * Carried so a card can be identified by WHICH artifact it is rather than by
   * its position in one tool call. The audio and video renderers use the card id
   * as a DOM id for the Omakase container, and two clips in one transcript would
   * otherwise both be `generated-0` and collide.
   */
  key?: string;
  /**
   * The job that produced it.
   *
   * Read from the ENCLOSING record rather than from the output, because it is
   * what `POST models/jobs/{jobId}/save` is addressed by — the artifact itself
   * carries no handle the save route accepts. A card without it can still be
   * shown; it just cannot be saved, which is why the action row is conditional
   * on it rather than the card being suppressed.
   */
  jobId?: string;
}

/**
 * The outputs of a model job record, as `GET models/jobs/{jobId}` returns it.
 *
 * Only ever given the job read's response: the chat learns WHICH
 * outputs to show from `media.generated` parts and never reads tool arguments
 * or results for media. The job read is what presigns, so this is the
 * one place a presigned URL reaches the transcript. Generated output is not an
 * asset: it has no id and no `/media/thumb/*` path, only the job's URL, which
 * expires.
 */
export function generatedMediaIn(...payloads: unknown[]): GeneratedMedia[] {
  const found: GeneratedMedia[] = [];
  const seen = new Set<string>();
  const MAX = 8;

  // `jobId` lives on the record ENCLOSING the outputs, so it is carried down rather
  // than looked for on the artifact. The nearest enclosing value wins: a payload
  // naming several jobs would otherwise attribute every artifact to whichever
  // appeared first.
  //
  // The SOURCE asset is not read here: it comes from the media.generated part,
  // which the runtime filled from its own generation call.
  const walk = (node: unknown, depth: number, context: { jobId?: string }): void => {
    if (found.length >= MAX || depth > 8 || node == null) return;
    if (Array.isArray(node)) {
      for (const item of node) walk(item, depth + 1, context);
      return;
    }
    if (typeof node !== 'object') return;

    const record = node as Record<string, unknown>;
    const inherited = {
      jobId: typeof record.jobId === 'string' && record.jobId ? record.jobId : context.jobId,
    };
    // Identified by an S3 key alongside a URL, which is what a stored media
    // output looks like and what nothing else in these payloads does. Keyed on
    // the object rather than the enclosing field name so it survives a rename
    // of `mediaOutputs`.
    const url = record.url;
    if (typeof url === 'string' && url.length > 0 && typeof record.s3Key === 'string') {
      if (!seen.has(record.s3Key)) {
        seen.add(record.s3Key);
        found.push({
          url,
          key: record.s3Key,
          ...(typeof record.contentType === 'string' ? { contentType: record.contentType } : {}),
          ...(typeof record.sizeBytes === 'number' ? { sizeBytes: record.sizeBytes } : {}),
          ...(inherited.jobId ? { jobId: inherited.jobId } : {}),
        });
      }
      return;
    }
    for (const value of Object.values(record)) walk(value, depth + 1, inherited);
  };

  for (const payload of payloads) {
    if (typeof payload === 'string') {
      try {
        walk(JSON.parse(payload), 0, {});
      } catch {
        /* not JSON — nothing to read */
      }
    } else {
      walk(payload, 0, {});
    }
  }
  return found;
}

/**
 * Card data for a generated artifact.
 *
 * Labelled "Generated image" rather than given a filename: the object's key is a
 * job id and a user has no use for it, while the label has to say plainly that
 * this is new output and not something from the library.
 */
export function toGeneratedCardData(media: GeneratedMedia, index: number): AssetCardData {
  const isVideo = media.contentType?.startsWith('video/') ?? false;
  const isAudio = media.contentType?.startsWith('audio/') ?? false;
  const type: AssetCardData['type'] = isVideo ? 'video' : isAudio ? 'audio' : 'image';
  const noun = isVideo ? 'video' : isAudio ? 'audio' : 'image';
  return {
    // Keyed by the artifact, not by position: this becomes the DOM id of the
    // Omakase container, and two clips in one transcript would both be
    // `generated-0` and collide.
    //
    // Reduced to characters that are safe in a CSS selector. The raw key
    // carries slashes and dots, and anything building `#${id}` from it — a
    // player looking up its own container, a test — would produce an invalid
    // selector rather than a miss. The key is unique per artifact before and
    // after the substitution, since only separators change.
    id: media.key ? `generated-${media.key.replace(/[^a-zA-Z0-9]+/g, '-')}` : `generated-${index}`,
    filename: `Generated ${noun}`,
    fileType: type.charAt(0).toUpperCase() + type.slice(1),
    dateCreated: '',
    dateModified: '',
    type,
    // `mediaUrl` for audio and video, `thumbnail` for an image.
    //
    // The card's audio and video renderers mount an Omakase player from
    // `mediaUrl` — the audio one in its COMPACT audio theme — and skip proxy
    // resolution when it is already set, which is what a generated artifact
    // needs: it has no asset id to resolve against. Putting the clip in
    // `thumbnail` instead would hand an mp4 to an <img>.
    ...(type === 'image' ? { thumbnail: media.url } : { mediaUrl: media.url }),
  };
}

export function ChatGeneratedMediaCard({
  media,
  index,
  sourceAssetIds,
}: {
  media: GeneratedMedia;
  index: number;
  /**
   * The assets this generation declared it was made from, primary source first.
   *
   * Empty when the generation named none, which keeps the source-bearing saves
   * off the card: `derivative_of` without a source is not a well-formed
   * instruction, and offering an action that cannot succeed is worse than not
   * offering it.
   */
  sourceAssetIds?: readonly string[];
}) {
  const { t } = useI18n(['chat']);
  // A URL from stored history is expired by definition — a presigned link lives
  // ~15 minutes and the REFERENCE is what persists. Re-mint it from the job rather
  // than rendering a broken image; the job route already presigns, and it is also
  // the thing that knows whether the artifact still exists at all.
  const stale = isPresignedUrlExpired(media.url);
  const [rehydrated, setRehydrated] = useState<GeneratedMedia | null>(null);
  const [gone, setGone] = useState(false);

  useEffect(() => {
    if (!stale || !media.jobId || rehydrated || gone) return;
    let cancelled = false;
    void (async () => {
      try {
        const response = await api.get<{ data?: unknown }>(`models/jobs/${media.jobId}`);
        if (cancelled) return;
        // The same extractor as the live path, so a re-minted output is shaped
        // exactly like the original. Matched on the s3 key, falling back to
        // position, because a multi-output job must not swap its artifacts.
        const outputs = generatedMediaIn(response?.data);
        const fresh = outputs.find((m) => m.key === media.key) ?? outputs[index];
        if (fresh?.url && !isPresignedUrlExpired(fresh.url)) setRehydrated(fresh);
        else setGone(true);
      } catch {
        // The job is gone, or its artifact aged out of the working bucket.
        if (!cancelled) setGone(true);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [stale, media.jobId, media.key, index, rehydrated, gone]);

  const effective = rehydrated ?? media;
  const cardData = useMemo(() => toGeneratedCardData(effective, index), [effective, index]);

  // Terminal, and worth saying plainly. A generation nobody saved expires with the
  // working bucket, so there is nothing to show and nothing to retry.
  if (gone) {
    return (
      <div className={`my-1 ${CHAT_CARD_WIDTH}`}>
        <div className="rounded border border-[var(--color-border)] bg-[var(--color-surface-variant)] px-2 py-1.5 text-[11px] text-[var(--color-text-tertiary)]">
          {t('chat:HISTORY.MEDIA_UNAVAILABLE', {
            defaultValue:
              'This generated media is no longer available — it was not saved to the library.',
          })}
        </div>
      </div>
    );
  }

  // Waiting on a re-mint. Not an error: the reference is intact, the link is not.
  if (stale && !rehydrated) {
    return (
      <div className={`my-1 ${CHAT_CARD_WIDTH}`}>
        <div className="rounded border border-[var(--color-border)] bg-[var(--color-surface-variant)] px-2 py-1.5 text-[11px] text-[var(--color-text-tertiary)]">
          {t('chat:HISTORY.RESTORING_PREVIEW', { defaultValue: 'Restoring preview…' })}
        </div>
      </div>
    );
  }

  return (
    <div className={`my-1 ${CHAT_CARD_WIDTH}`}>
      <ChatCardConfig>
        <CompactAssetCard data={cardData} showLabel />
      </ChatCardConfig>
      {/* The artifact expires with its working bucket, so the row that keeps it
                belongs beside it rather than somewhere the user has to go looking. */}
      <GeneratedMediaSaveRow media={effective} sourceAssetIds={sourceAssetIds} />
    </div>
  );
}

/**
 * An unfinished generation job, named by a keyless `media.generated` part.
 *
 * Video routinely outlives the 25-second inline wait — nova-reel takes one to
 * three minutes — so the tool answers with a job id instead of a clip, and the
 * runtime's part names only the job. The UI polls the job and finishes what the
 * agent started.
 */
export interface PendingMediaJob {
  jobId: string;
  status: string;
}

/**
 * Finish a generation the agent could only start.
 *
 * Polls until the job reaches a terminal state, then renders the media with the
 * same card as an inline result, so a slow video is presented exactly like a fast
 * image rather than as a different kind of thing.
 *
 * Gives up after a bounded number of attempts rather than polling forever: a job
 * that has not finished by then has almost certainly failed in a way the job
 * record will explain, and an indefinite spinner in a transcript is worse than a
 * sentence saying so.
 */
export function ChatPendingMediaCard({
  job,
  sourceAssetIds,
}: {
  job: PendingMediaJob;
  /** The generation's declared sources, from its media.generated part. */
  sourceAssetIds?: readonly string[];
}) {
  const { t } = useI18n(['chat']);
  const [outputs, setOutputs] = useState<GeneratedMedia[] | null>(null);
  const [failed, setFailed] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;

    // Five minutes, expressed as a deadline rather than an attempt count so
    // the budget does not silently change if the interval is ever tuned.
    //
    // Sized for the slowest path that reaches here: nova-reel runs one to
    // three minutes for a 6-second clip, and a queued job can wait behind
    // another before it starts. Anything still unfinished after five minutes
    // is a job worth looking at rather than waiting on.
    const deadline = Date.now() + 5 * 60 * 1000;
    const POLL_INTERVAL_MS = 5000;

    const poll = async () => {
      if (cancelled) return;
      try {
        const response = await api.get<{
          data?: {
            status?: string;
            mediaOutputs?: Record<string, unknown>[] | null;
            result?: { error?: { message?: string } } | null;
          };
        }>(`models/jobs/${job.jobId}`);
        const data = response?.data;
        if (cancelled) return;

        if (data?.status === 'succeeded') {
          setOutputs(generatedMediaIn(data));
          return;
        }
        if (data?.status === 'failed') {
          setFailed(data.result?.error?.message ?? 'The generation failed.');
          return;
        }
      } catch {
        // A transient read failure is not the job failing; keep waiting.
      }
      if (Date.now() >= deadline) {
        // Naming the job matters: it is still running on the platform, and
        // this is the only handle the user has to go and look at it.
        setFailed(`Still generating after 5 minutes — job ${job.jobId}.`);
        return;
      }
      timer = setTimeout(poll, POLL_INTERVAL_MS);
    };

    timer = setTimeout(poll, 3000);
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [job.jobId]);

  if (failed) {
    return <div className="my-2 text-xs text-[var(--color-text-tertiary)]">{failed}</div>;
  }
  if (!outputs) {
    return (
      <div className="my-2 text-xs text-[var(--color-text-tertiary)]">
        {t('chat:HISTORY.GENERATING_MEDIA', { defaultValue: 'Generating media…' })}
      </div>
    );
  }
  return (
    <>
      {outputs.map((media, index) => (
        <ChatGeneratedMediaCard
          key={media.key ?? media.url}
          media={media}
          index={index}
          sourceAssetIds={sourceAssetIds}
        />
      ))}
    </>
  );
}

/**
 * Asset ids referenced by a tool call, in first-seen order and de-duplicated.
 *
 * Read from the tool's arguments and result rather than from a new protocol
 * field, so every asset-touching tool renders a card without the agent having to
 * learn a second way to say "this asset": `invoke_model` names one in
 * `ref.assetId`, `search_assets` returns many, and get/update/run name one each.
 *
 * Deliberately shape-agnostic — it walks the JSON for `assetId` keys instead of
 * pattern-matching per tool, because a per-tool matcher silently renders nothing
 * the day a tool's payload shape changes.
 */
/** A value filled in at run time: a `{{…}}` reference or a `${…}` placeholder. */
const RUNTIME_REFERENCE = /\{\{.*\}\}|\$\{[^}]+\}/;

export function assetIdsIn(...payloads: unknown[]): string[] {
  const found: string[] = [];
  const seen = new Set<string>();
  const MAX = 12; // A search can return many; a transcript should not become a grid.

  const walk = (node: unknown, depth: number): void => {
    if (found.length >= MAX || depth > 8 || node == null) return;
    if (Array.isArray(node)) {
      for (const item of node) walk(item, depth + 1);
      return;
    }
    if (typeof node !== 'object') return;
    for (const [key, value] of Object.entries(node as Record<string, unknown>)) {
      // A pipeline setting like `{{nodes.trigger.output.assetId}}` names an asset only
      // at run time; fetching it as an id shows "could not be loaded" (found on a test deployment).
      if (
        key === 'assetId' &&
        typeof value === 'string' &&
        value.length > 0 &&
        !RUNTIME_REFERENCE.test(value)
      ) {
        if (!seen.has(value)) {
          seen.add(value);
          found.push(value);
        }
      } else {
        walk(value, depth + 1);
      }
    }
  };

  for (const payload of payloads) {
    if (typeof payload === 'string') {
      // Tool args/results arrive as JSON text on some parts.
      try {
        walk(JSON.parse(payload), 0);
      } catch {
        /* not JSON — nothing to read */
      }
    } else {
      walk(payload, 0);
    }
  }
  return found;
}
