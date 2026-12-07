/**
 * Import job API hooks.
 *
 * Three rules make this file what it is, and each of them is a correctness rule
 * rather than an optimization:
 *
 * 1. **Poll until `settled`, not until terminal**. A cancel goes terminal
 *    while a dispatched task is still running, so a client that stopped at terminal
 *    would render "stopped clean" over a resource that landed a moment later — and
 *    never correct itself, because it had stopped asking.
 * 2. **Discard a response older than what we hold.** Job reads carry the item
 *    `version`; two in-flight polls can resolve out of order, and rendering the older
 *    one moves an operational surface *backwards*. React Query has no notion of this,
 *    so the guard lives in the fetcher.
 * 3. **The client computes no eligibility and no counts**. `availableActions`
 *    and `counts` are rendered verbatim. A local predicate would be a second copy of
 *    the transition table whose failure mode is silent: withholding Roll back from a
 *    job whose only landed resource is `created_inactive` leaves live tenant resources
 *    with no cleanup path.
 */
import {
  keepPreviousData,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { api } from '@/shared/api';
import { logger } from '@/utils/logger';
import type { ImportJob, ImportJobSummary, ImportsListSummary, JobActionName } from '../types';
import { progressFor } from '../config/jobProgress';
import { toKeySegment } from '@/i18n/keySegment';

const IMPORTS_PATH = 'templates/imports';

/** How often a live job is re-read. */
export const JOB_POLL_INTERVAL_MS = 3000;

export const jobKeys = {
  all: ['templates', 'imports'] as const,
  list: (state?: string) => [...jobKeys.all, 'list', state ?? 'any'] as const,
  detail: (jobId: string) => [...jobKeys.all, 'detail', jobId] as const,
};

// Version-monotonic reads

/**
 * Keep the newest job we have seen, per job id.
 *
 * Module-scoped rather than per-hook because two surfaces can watch one job (the
 * list row and the detail page), and a version high-water mark that reset per
 * component would let one of them regress while the other did not.
 */
const highWaterMarks = new Map<string, number>();

/** Reset the version guard. Test seam; also called when a job settles for good. */
export function forgetJobVersion(jobId: string): void {
  highWaterMarks.delete(jobId);
}

/**
 * Record a job version we received outside the poll (a submit or bindings
 * response IS the job). Exported for `api/imports.ts`, whose submit mutation
 * seeds the cache — without recording here, the next poll could be discarded
 * as stale against a mark that was never set.
 */
export function recordJobVersion(jobId: string, version: number): void {
  const seen = highWaterMarks.get(jobId) ?? -1;
  if (version > seen) highWaterMarks.set(jobId, version);
}

export function resetJobVersions(): void {
  highWaterMarks.clear();
}

async function fetchJob(jobId: string, previous?: ImportJob): Promise<ImportJob> {
  const response = await api.get<{ data?: ImportJob }>(
    `${IMPORTS_PATH}/${encodeURIComponent(jobId)}`
  );
  const job = response.data;
  if (!job) throw new Error('Import job response carried no data');

  const seen = highWaterMarks.get(jobId) ?? -1;
  if (job.version < seen) {
    // Out-of-order poll. Keeping the newer value is the whole point: rendering this
    // one would show a state that has already stopped holding.
    logger.warn('Discarded a stale import job read', {
      jobId,
      received: job.version,
      holding: seen,
    });
    return previous ?? job;
  }
  highWaterMarks.set(jobId, job.version);
  return job;
}

// Tab visibility

/**
 * Whether the tab is visible.
 *
 * Polling pauses when it is not: a background tab watching a parked job would poll
 * for as long as the job waits, which can be days.
 */
export function useTabVisible(): boolean {
  const [visible, setVisible] = useState(
    () => typeof document === 'undefined' || document.visibilityState !== 'hidden'
  );
  useEffect(() => {
    if (typeof document === 'undefined') return;
    const onChange = () => setVisible(document.visibilityState !== 'hidden');
    document.addEventListener('visibilitychange', onChange);
    return () => document.removeEventListener('visibilitychange', onChange);
  }, []);
  return visible;
}

// Queries

/** One job, refreshed until it is settled. */
export function useImportJob(jobId: string | null) {
  const visible = useTabVisible();

  return useQuery({
    queryKey: jobKeys.detail(jobId ?? ''),
    queryFn: ({ client }) =>
      fetchJob(jobId as string, client.getQueryData<ImportJob>(jobKeys.detail(jobId as string))),
    enabled: Boolean(jobId),
    // `settled`, not `terminal`. The server derives it as terminal AND nothing in
    // flight, so this is the one flag that knows whether a late write can still land.
    refetchInterval: (query) => {
      const job = query.state.data;
      if (!job) return JOB_POLL_INTERVAL_MS;
      if (job.settled) return false;
      return visible ? JOB_POLL_INTERVAL_MS : false;
    },
    refetchIntervalInBackground: false,
    // Always refetch on mount: a job the user navigated away from has almost
    // certainly moved.
    staleTime: 0,
  });
}

interface ImportsListPage {
  items: ImportJobSummary[];
  summary: ImportsListSummary;
  nextCursor: string | null;
}

const EMPTY_SUMMARY: ImportsListSummary = {
  running: 0,
  awaitingInput: 0,
  needsRecovery: 0,
  concurrencyUsed: 0,
  concurrencyLimit: 0,
};

/**
 * The tenant's import history plus the server-computed strip.
 *
 * Cursor-paginated to match the backend (`pagination.nextCursor`): the history is
 * newest-first over the whole retention window, and a hook that silently read only
 * the first page would present twenty jobs as the tenant's entire history.
 */
export function useImportsList(state?: string) {
  const visible = useTabVisible();

  return useInfiniteQuery({
    queryKey: jobKeys.list(state),
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam }): Promise<ImportsListPage> => {
      const params = new URLSearchParams();
      if (state) params.set('state', state);
      if (pageParam) params.set('cursor', pageParam);
      const search = params.size > 0 ? `?${params}` : '';
      const response = await api.get<{
        data?: { items?: ImportJobSummary[]; pagination?: { nextCursor?: string | null } };
        meta?: { summary?: ImportsListSummary };
      }>(`${IMPORTS_PATH}${search}`);
      return {
        items: response.data?.items ?? [],
        // Rendered verbatim. Recomputing the strip from `items` would count
        // one page while the server counts the partition, and the two disagreeing is
        // worse than showing neither.
        summary: response.meta?.summary ?? EMPTY_SUMMARY,
        nextCursor: response.data?.pagination?.nextCursor ?? null,
      };
    },
    getNextPageParam: (lastPage) => lastPage.nextCursor ?? undefined,
    // Changing the state filter is a new query key; without this the rows and the
    // summary strip blank out for the round trip and the view reads as reloading.
    placeholderData: keepPreviousData,
    // The list refreshes on the same cadence as a job while anything is moving, so a
    // user watching the history sees a submission land without reloading.
    refetchInterval: (query) => {
      const pages = query.state.data?.pages;
      if (!pages || pages.length === 0) return JOB_POLL_INTERVAL_MS;
      const summary = pages[0].summary;
      const moving = summary.running + summary.awaitingInput > 0;
      return moving && visible ? JOB_POLL_INTERVAL_MS : false;
    },
    refetchIntervalInBackground: false,
  });
}

// Actions

// The action names are the server's vocabulary, so they live in `types.ts` beside the
// job shape that carries them rather than being restated here.

/**
 * Answer a parked job's binding requirements and resume it.
 *
 * Separate from {@link useJobAction} because it is not one of the offered actions: it
 * carries a body, it is only ever available on a parked job, and the server refuses it
 * outright on any other state. Folding it into the action mutation would put a payload on
 * a signature whose whole point is that the caller passes an action the server named.
 *
 * On success the job is written straight into the cache, so the page shows `in_progress`
 * without waiting for the next poll — the response *is* the job.
 */
export function useSubmitBindings(jobId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (bindings: Record<string, string>): Promise<ImportJob> => {
      // `api.post(url, body)` — the second argument IS the body; a `{ json: }`
      // wrapper reaches the route as a literal "json" key and strict parsing
      // refuses it (found live on the preview route, same client shape here).
      const response = await api.post<{ data?: ImportJob }>(
        `${IMPORTS_PATH}/${encodeURIComponent(jobId)}/bindings`,
        { bindings }
      );
      if (!response.data) throw new Error('Import bindings response carried no data');
      return response.data;
    },
    onSuccess: (job) => {
      highWaterMarks.set(jobId, job.version);
      queryClient.setQueryData(jobKeys.detail(jobId), job);
      // The tenant-wide strip moves too: a resumed job leaves `awaitingInput`.
      void queryClient.invalidateQueries({ queryKey: jobKeys.all });
    },
  });
}

/**
 * Take an action on a job.
 *
 * The caller passes an action the **server offered**; this hook does not decide
 * availability. On success both the job and the list are invalidated, because a
 * cancel changes the tenant-wide strip as well as the row.
 */
export function useJobAction(jobId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (action: JobActionName): Promise<ImportJob> => {
      const response = await api.post<{ data?: ImportJob }>(
        `${IMPORTS_PATH}/${encodeURIComponent(jobId)}/${action}`,
        {}
      );
      if (!response.data) throw new Error(`Import ${action} response carried no data`);
      return response.data;
    },
    onSuccess: (job) => {
      highWaterMarks.set(jobId, job.version);
      queryClient.setQueryData(jobKeys.detail(jobId), job);
      void queryClient.invalidateQueries({ queryKey: jobKeys.all });
    },
  });
}

// Announcements

export interface JobAnnouncement {
  /** Polite for rollup changes, assertive for the one terminal transition. */
  politeness: 'polite' | 'assertive';
  /**
   * An i18n key, resolved by the consumer — **not** a message.
   *
   * The fold used to build English sentences (`` `import ${job.state}` ``), which meant a
   * screen-reader user on a French locale heard the one part of the page that was never
   * translated, and heard "import completed" for an update. A key plus params keeps the
   * policy here (what to announce, and when) and the wording where every other string
   * lives.
   */
  key: string;
  params?: Record<string, string | number>;
  /**
   * An optional second key, announced after `key`, carrying the localized *meaning*.
   *
   * The terminal announcement names the state literally, matching the pill a sighted user
   * reads. That token is not translated by design, so on its own a screen-reader user
   * heard the one part of the page with no localized meaning. This is the consequence
   * sentence that already sits beneath the pill — reused rather than duplicated into a
   * second state vocabulary that would drift from it.
   */
  detailKey?: string;
}

/** What we have announced so far, carried between observations. */
interface AnnouncementMemo {
  /** Signature of the observation this memo was reduced from. */
  signature: string;
  announcement: JobAnnouncement | null;
  /** Last rollup we have seen, announced or merely seeded. */
  rollup: string | null;
  announcedTerminal: boolean;
}

const NOTHING_ANNOUNCED: AnnouncementMemo = {
  signature: '',
  announcement: null,
  rollup: null,
  announcedTerminal: false,
};

/**
 * Exactly the fields the announcement policy reads.
 *
 * Keyed on **values, not object identity**: a caller that reconstructs the job object
 * each render — a mapped row, a defaulted object — would otherwise never converge, and
 * a render-phase fold that cannot converge is not a wasted render but a crash. Keying
 * on values also says something true: two observations that agree on these five fields
 * have nothing to announce between them.
 */
function announcementSignature(job: ImportJob | undefined): string {
  if (!job) return '';
  const { done, total, failed } = progressFor(job);
  return `${job.state}|${job.settled}|${done}|${total}|${failed}`;
}

/**
 * Fold one observation of a job into what should be announced.
 *
 * Pure, so the whole announcement policy cannot depend on when an effect happened to
 * run.
 */
function reduceAnnouncement(
  prev: AnnouncementMemo,
  job: ImportJob | undefined,
  signature: string
): AnnouncementMemo {
  if (!job) return { ...prev, signature };
  // Which vocabulary the row counts belong to. An update's rows land on the update
  // axis, so an import-worded announcement would report a number that never moves.
  const isUpdate = job.kind === 'update' || job.kind === 'uninstall';
  const progress = progressFor(job);

  if (job.settled) {
    // Announce once, then stop announcing entirely. The early return is load-bearing:
    // falling through to the rollup branch would replace the assertive terminal
    // message with a polite count — the one message the user was waiting for,
    // overwritten by one already on screen.
    if (prev.announcedTerminal) return { ...prev, signature };
    return {
      signature,
      announcement: {
        politeness: 'assertive',
        key:
          job.kind === 'uninstall'
            ? 'templates:JOB.ANNOUNCE.UNINSTALL_TERMINAL'
            : isUpdate
              ? 'templates:JOB.ANNOUNCE.UPDATE_TERMINAL'
              : 'templates:JOB.ANNOUNCE.IMPORT_TERMINAL',
        params: { state: job.state },
        // The localized consequence for this state, which is what a sighted user reads
        // beneath the pill. The state token itself stays literal on purpose (
        // the colour is the fast read, the text is the precise one, and a state the
        // client does not recognise must still announce as itself) — so rather than
        // inventing a second, parallel state vocabulary that would drift from the pill,
        // the announcement carries the sentence that already exists.
        // An uninstall has its own consequence sentences; the import ones would announce
        // "Everything planned was created" over a removal (found on a live deploy).
        detailKey:
          job.kind === 'uninstall'
            ? `templates:JOB.UNINSTALL_CONSEQUENCE.${toKeySegment(job.state)}`
            : `templates:JOB.CONSEQUENCE.${toKeySegment(job.state)}`,
      },
      rollup: prev.rollup,
      announcedTerminal: true,
    };
  }

  // A settled job can go unsettled again: retry moves `partial_failed` back to
  // `in_progress`. Re-arming here rather than latching for the life of the component
  // is what makes the retry's own landing announce.
  const rearmed = { ...prev, signature, announcedTerminal: false };

  // The rollup is the fraction plus the failure count — not the whole row set — so a
  // single row changing status does not re-announce a number that did not move.
  const rollup = `${progress.done}/${progress.total}:${progress.failed}`;
  if (rollup === prev.rollup) return rearmed;
  // Arriving on a page is not a change. Seed the baseline silently, so a user who
  // opens a job already at 3 of 10 hears the move to 4, not the 3.
  if (prev.rollup === null) return { ...rearmed, rollup };

  const suffix = progress.failed > 0 ? 'WithFailures' : '';
  return {
    ...rearmed,
    rollup,
    announcement: {
      politeness: 'polite',
      key: `templates:JOB.ANNOUNCE.${toKeySegment(`${isUpdate ? 'updateProgress' : 'importProgress'}${suffix}`)}`,
      params: { done: progress.done, total: progress.total, failed: progress.failed },
    },
  };
}

/**
 * What a screen reader should hear, and when.
 *
 * Three rules from the UX spine, and the third is the one that makes the feature
 * usable at all:
 *
 * - the job-level rollup announces **politely, and only when the rollup changes**;
 * - a terminal transition announces **once, assertively**;
 * - per-resource announcements fire **only for failures** — announcing every row on a
 *   hundred-resource import turns the page into an unusable stream, so the count of
 *   failures is announced rather than each success.
 *
 * The fold runs **during render**, using React's documented pattern for deriving
 * state from a changed input, rather than in an effect. An effect would commit the
 * previous announcement first and then immediately replace it, which for a live region
 * is not a wasted render but a wrong one: the region's content changing twice can be
 * announced twice.
 */
export function useJobAnnouncement(job: ImportJob | undefined): JobAnnouncement | null {
  const [memo, setMemo] = useState<AnnouncementMemo>(NOTHING_ANNOUNCED);

  const signature = announcementSignature(job);
  if (memo.signature !== signature) {
    setMemo(reduceAnnouncement(memo, job, signature));
    // React re-renders immediately with the folded value, so this pass is discarded
    // and never reaches the live region.
    return null;
  }

  return memo.announcement;
}
