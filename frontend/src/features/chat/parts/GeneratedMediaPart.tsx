/**
 * The `media.generated` part: one generated output, with its save row.
 *
 * The part names the job and the stored output and carries no URL, because a
 * presigned URL expires. A keyed part reads a fresh preview URL from
 * `GET models/jobs/{jobId}` and finds its output by storage key. A keyless part
 * stands for a job that has no output yet and hands it to the polling card,
 * which shows the outputs when the job finishes.
 *
 * The sources come from the part, which the runtime filled from its own
 * generation call. Nothing here reads tool arguments or results.
 */
import { useContext, useEffect, useState } from 'react';
import { useI18n } from '@/i18n';
import { api } from '@/shared/api';
import {
  CHAT_CARD_WIDTH,
  ChatGeneratedMediaCard,
  ChatPendingMediaCard,
  generatedMediaIn,
  type GeneratedMedia,
} from '../runtime/ChatAssetCard';
import { GeneratedMediaIndexContext, entryOf, viewOf } from './generatedMediaIndex';
import type { PartProps } from './partRegistry';

const UNFINISHED = new Set(['queued', 'processing']);

function sourcesOf(payload: Record<string, unknown>): string[] {
  const raw = payload.sourceAssetIds;
  return Array.isArray(raw) ? raw.filter((v): v is string => typeof v === 'string' && !!v) : [];
}

function Note({ children }: { children: React.ReactNode }) {
  return (
    <div className={`my-1 ${CHAT_CARD_WIDTH}`}>
      <div className="rounded border border-[var(--color-border)] bg-[var(--color-surface-variant)] px-2 py-1.5 text-[11px] text-[var(--color-text-tertiary)]">
        {children}
      </div>
    </div>
  );
}

/** A stored output: its preview URL comes from the job read. */
function StoredOutput({
  jobId,
  storageKey,
  sourceAssetIds,
}: {
  jobId: string;
  storageKey: string;
  sourceAssetIds: readonly string[];
}) {
  const { t } = useI18n(['chat']);
  const [media, setMedia] = useState<GeneratedMedia | null>(null);
  const [gone, setGone] = useState(false);

  useEffect(() => {
    // State resets through the parent's key, which names the job and output.
    let cancelled = false;
    void (async () => {
      try {
        const response = await api.get<{ data?: unknown }>(`models/jobs/${jobId}`);
        if (cancelled) return;
        const found = generatedMediaIn(response?.data).find((m) => m.key === storageKey);
        if (found) setMedia({ ...found, jobId });
        else setGone(true);
      } catch {
        // The job is gone, or its output aged out of the working bucket.
        if (!cancelled) setGone(true);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [jobId, storageKey]);

  if (gone) {
    return (
      <Note>
        {t('chat:HISTORY.MEDIA_UNAVAILABLE', {
          defaultValue:
            'This generated media is no longer available — it was not saved to the library.',
        })}
      </Note>
    );
  }
  if (!media) {
    return <Note>{t('chat:HISTORY.LOADING_PREVIEW', { defaultValue: 'Loading preview…' })}</Note>;
  }
  return <ChatGeneratedMediaCard media={media} index={0} sourceAssetIds={sourceAssetIds} />;
}

export interface GeneratedMediaOutputProps {
  jobId: string;
  /** A stored output; absent for a job that has no output yet (the polling card). */
  storageKey?: string;
  /** `queued`, `processing`, `failed`, ...; anything unfinished polls. Default `processing`. */
  jobStatus?: string;
  sourceAssetIds?: readonly string[];
}

/**
 * One generated output, standalone: no thread, no index context. The thread's part
 * (below) decides WHICH part shows an output; the Generated tab can place this directly.
 */
export function GeneratedMediaOutput({
  jobId,
  storageKey,
  jobStatus = 'processing',
  sourceAssetIds = [],
}: GeneratedMediaOutputProps) {
  const { t } = useI18n(['chat']);
  if (storageKey) {
    return (
      <StoredOutput
        key={`${jobId}:${storageKey}`}
        jobId={jobId}
        storageKey={storageKey}
        sourceAssetIds={sourceAssetIds}
      />
    );
  }
  if (jobStatus === 'failed') {
    return (
      <Note>{t('chat:HISTORY.GENERATION_FAILED', { defaultValue: 'The generation failed.' })}</Note>
    );
  }
  // Unfinished, or finished without an output in this part: the polling card
  // reads the job until it has its outputs.
  return (
    <ChatPendingMediaCard
      job={{ jobId, status: UNFINISHED.has(jobStatus) ? jobStatus : 'processing' }}
      sourceAssetIds={sourceAssetIds}
    />
  );
}

export function GeneratedMediaPart({ part }: PartProps) {
  const index = useContext(GeneratedMediaIndexContext);
  const entry = entryOf(part);
  if (!entry) return null;
  const view = viewOf(index, entry);
  if (!view.show) return null;
  return (
    <GeneratedMediaOutput
      jobId={entry.jobId}
      storageKey={entry.storageKey}
      jobStatus={view.jobStatus}
      sourceAssetIds={sourcesOf(part.payload)}
    />
  );
}
