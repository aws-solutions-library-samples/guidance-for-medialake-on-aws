/**
 * SubtitleViewer — the asset-detail player for subtitle/caption files.
 *
 * A subtitle has no picture or sound of its own, so this is a player built around
 * TIME rather than media: a scrubbable timeline at the bottom drives a playhead,
 * and the cue list above follows it — the active cue is centred and highlighted,
 * speaker turns are colour-coded from the marker palette, and clicking any cue
 * seeks to it. Play advances the playhead in real time (with a speed control) so a
 * reader can watch the text roll the way a viewer would see it.
 *
 * Cue source, in order:
 * 1. the `text.subtitles` segment lane (parsed + validated by subtitle-parse);
 * 2. a client-side parse of the verbatim proxy (SRT/WebVTT/SBV) when the lane is
 *    empty — pipeline not yet run, or an asset ingested before the lane existed;
 * 3. the raw proxy text, when even that yields nothing.
 *
 * The validation report (overlaps, reading speed, unplayable cues) is read from the
 * lane's writer execution when available and shown as a strip with jump-to.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { clsx } from 'clsx';
import {
  AlertTriangle,
  ChevronLeft,
  ChevronRight,
  FileCode,
  Pause,
  Play,
  Pin,
  PinOff,
} from 'lucide-react';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { Button } from '@/shared/components/ui/primitives';
import { resolveEntityMarkerColor, resolveMarkerColor } from '@/config/marker-colors';
import { useMarkerPalette } from '@/shared/player/useMarkerPalette';
import { useVirtualizer } from '@tanstack/react-virtual';

import { useNamespaceSegments } from '../../../api/segments';
import { useAssetMetadataRead } from '../../../api/metadata';
import type { PlayerProps } from '../../../types/player.types';
import {
  activeCueIndex,
  activeCues,
  cuesFromLaneItems,
  dialogueLines,
  formatCueTime,
  fractionToMs,
  isTurnStart,
  msToFraction,
  nextGroupStart,
  groupFindings,
  parseSubtitleSummary,
  parseSubtitleText,
  prevGroupStart,
  rulerStepMs,
  speakerLegend,
  thinFindings,
  totalDurationMs,
  type CueSource,
  type SubtitleCue,
} from './subtitleModel';

const SUBTITLE_LANE = 'text.subtitles';
const SUMMARY_NAMESPACE = 'subtitle.summary';
const SPEEDS = [0.5, 1, 1.5, 2] as const;
/** Estimated row height before measurement (two-line cue + gap). Only a starting guess:
 *  rows are measured once mounted, so the estimate affects scrollbar fidelity for a few
 *  frames and nothing else. */
const ROW_ESTIMATE_PX = 68;
/** Rows rendered beyond the viewport on each side. */
const OVERSCAN = 12;

// Speakers are identities, so they take the `people` ramp — the platform's
// per-entity palette (22 hues spanning hue families), the same one the people
// marker bar and the speaker-turns lane use, so a speaker is the same colour
// here as on the video's marker bar. `speech` is a lane-level token whose four
// tints are all blue: on it three speakers read as one colour (found live).
const SPEAKER_SPEC = { colorToken: 'people' } as const;
/** Legend chips shown before the rest fold behind "+N more". */
const LEGEND_COLLAPSE = 12;

/** Load the verbatim proxy text for the fallback parse / raw view. */
const FINDING_CODES = new Set([
  'overlap',
  'non_positive_duration',
  'out_of_order',
  'empty_cue',
  'reading_speed',
  'too_short',
  'duplicate_text',
]);

/** Known finding codes get a translated label; anything newer falls back to the code. */
function findingLabel(t: (key: string) => string, code: string) {
  return FINDING_CODES.has(code) ? t(`PLAYER.SUBTITLE.FINDING.${code.toUpperCase()}`) : code;
}

interface CueRowProps {
  cue: SubtitleCue;
  isActive: boolean;
  isPast: boolean;
  isTurn: boolean;
  color: string;
  onSeek: (ms: number) => void;
}

/** One cue: optional speaker-turn header, then the clickable row. */
function CueRow({ cue, isActive, isPast, isTurn, color, onSeek }: CueRowProps) {
  const exchange = dialogueLines(cue.text);
  return (
    <>
      {isTurn && cue.speaker && (
        <div className="flex items-center gap-2 mt-4 mb-1">
          <span
            aria-hidden="true"
            className="inline-block w-2 h-2 rounded-full"
            style={{ backgroundColor: color }}
          />
          <span className="text-xs font-semibold" style={{ color }}>
            {cue.speaker}
          </span>
        </div>
      )}
      <button
        type="button"
        onClick={() => onSeek(cue.startMs)}
        aria-current={isActive ? 'true' : undefined}
        className={clsx(
          'w-full text-left flex gap-3 items-start rounded-lg px-3 py-2 transition-colors duration-150',
          'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary',
          isActive
            ? 'bg-overlay-light text-text ring-1 ring-primary/40'
            : isPast
              ? 'text-text-tertiary hover:bg-overlay-light/60'
              : 'text-text-secondary hover:bg-overlay-light/60'
        )}
        style={{ borderLeft: `3px solid ${cue.speaker ? color : 'transparent'}` }}
      >
        <span className="shrink-0 font-mono text-[11px] text-text-tertiary tabular-nums pt-0.5">
          {formatCueTime(cue.startMs)}
        </span>
        {exchange ? (
          // A dash exchange (two speakers in one cue, the CC convention): each line hangs
          // on its own so the back-and-forth reads as one, without inventing speakers the
          // file never named.
          <span className={clsx('text-sm leading-6 min-w-0', isActive && 'font-medium')}>
            {exchange.map((line, i) => (
              <span key={i} className="block pl-3 -indent-3">
                {line}
              </span>
            ))}
          </span>
        ) : (
          <span
            className={clsx('whitespace-pre-line text-sm leading-6', isActive && 'font-medium')}
          >
            {cue.text}
          </span>
        )}
      </button>
    </>
  );
}

function useProxyText(url: string | undefined) {
  // Keyed on the url so a change resets both fields without a synchronous
  // setState inside the effect (which the compiler flags as a cascade risk).
  const [state, setState] = useState<{ url?: string; text: string | null; error: string | null }>({
    url,
    text: null,
    error: null,
  });
  useEffect(() => {
    if (!url) return;
    let mounted = true;
    fetch(url)
      .then(async (r) => {
        if (!r.ok) throw new Error(`Failed to fetch: ${r.statusText}`);
        return r.text();
      })
      .then((t) => mounted && setState({ url, text: t, error: null }))
      .catch(
        (e: unknown) =>
          mounted &&
          setState({ url, text: null, error: e instanceof Error ? e.message : 'fetch failed' })
      );
    return () => {
      mounted = false;
    };
  }, [url]);
  const current = state.url === url ? state : { url, text: null, error: null };
  return { text: current.text, error: current.error };
}

export default function SubtitleViewer({ asset, className }: PlayerProps) {
  const { t } = useI18n(['assets']);
  const palette = useMarkerPalette();

  // ---- cue sources -------------------------------------------------------
  const lane = useNamespaceSegments(asset.assetId, SUBTITLE_LANE, 'production');
  const laneItems = useMemo(() => lane.data?.pages.flatMap((p) => p.items) ?? [], [lane.data]);
  const { hasNextPage, isFetchingNextPage, fetchNextPage } = lane;
  useEffect(() => {
    if (hasNextPage && !isFetchingNextPage) void fetchNextPage();
  }, [hasNextPage, isFetchingNextPage, fetchNextPage]);

  const metadataRead = useAssetMetadataRead(asset.assetId);
  const summary = useMemo(
    () => parseSubtitleSummary(metadataRead.data?.metadata?.[SUMMARY_NAMESPACE]),
    [metadataRead.data]
  );

  const proxy = useProxyText(asset.url);
  const laneCues = useMemo(() => cuesFromLaneItems(laneItems), [laneItems]);
  const laneCueCount = laneCues.length;
  useEffect(() => {
    if (proxy.error && laneCueCount > 0) {
      logger.debug('[SubtitleViewer] proxy fetch failed; lane cues in use', { error: proxy.error });
    }
  }, [proxy.error, laneCueCount]);
  const proxyCues = useMemo(
    () => (laneCues.length === 0 && proxy.text ? parseSubtitleText(proxy.text) : []),
    [laneCues.length, proxy.text]
  );
  const source: CueSource = laneCues.length > 0 ? 'lane' : 'proxy';
  const cues: SubtitleCue[] = laneCues.length > 0 ? laneCues : proxyCues;
  const durationMs = useMemo(() => totalDurationMs(cues), [cues]);
  const legend = useMemo(() => speakerLegend(cues), [cues]);

  // ---- time + playback ---------------------------------------------------
  const [timeMs, setTimeMs] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState<(typeof SPEEDS)[number]>(1);
  const [follow, setFollow] = useState(true);
  const [legendExpanded, setLegendExpanded] = useState(false);
  const [showRaw, setShowRaw] = useState(false);
  const rafRef = useRef<number | null>(null);
  const lastTickRef = useRef<number | null>(null);

  const findingGroups = useMemo(() => groupFindings(summary?.findings), [summary]);
  // Errors always paint; warnings are thinned to at most one per ~0.4% of the width so a
  // file with 360 of them still shows a readable density instead of a solid band.
  const findingTicks = useMemo(
    () => thinFindings(summary?.findings, durationMs),
    [summary, durationMs]
  );
  // Findings index the SOURCE cue; a cue the lane dropped as unplayable would make that
  // index off by one, so navigation uses the reported TIME throughout.
  // Next cue by this speaker after the playhead, wrapping to their first.
  const nextSpeakerCueMs = useCallback(
    (speaker: string) => {
      const after = cues.find((c) => c.speaker === speaker && c.startMs > timeMs + 1);
      return (after ?? cues.find((c) => c.speaker === speaker))?.startMs ?? timeMs;
    },
    [cues, timeMs]
  );

  const nextFindingMs = useCallback(
    (code: string) => {
      const items = findingGroups.find((g) => g.code === code)?.items ?? [];
      if (items.length === 0) return 0;
      return (items.find((f) => f.atMs > timeMs + 1) ?? items[0]).atMs;
    },
    [findingGroups, timeMs]
  );

  useEffect(() => {
    if (!playing) {
      lastTickRef.current = null;
      return;
    }
    const tick = (now: number) => {
      const last = lastTickRef.current ?? now;
      lastTickRef.current = now;
      setTimeMs((prev) => {
        const next = prev + (now - last) * speed;
        if (next >= durationMs) {
          setPlaying(false);
          return durationMs;
        }
        return next;
      });
      rafRef.current = requestAnimationFrame(tick);
    };
    rafRef.current = requestAnimationFrame(tick);
    return () => {
      if (rafRef.current) cancelAnimationFrame(rafRef.current);
    };
  }, [playing, speed, durationMs]);

  const seek = useCallback(
    (ms: number) => {
      setTimeMs(Math.min(durationMs, Math.max(0, ms)));
      setFollow(true);
    },
    [durationMs]
  );

  // Play at the end restarts from the top. The tick stops itself at durationMs, so
  // without this Play (or Space) at the end flipped to playing and back within one
  // frame — a button that visibly did nothing.
  // Starting playback also resumes follow: having scrolled away, pressing Play means
  // "show me where we are", and a list that stays parked at the wrong place reads as
  // broken (found live).
  const togglePlay = useCallback(() => {
    if (!playing) {
      if (timeMs >= durationMs && durationMs > 0) setTimeMs(0);
      setFollow(true);
    }
    setPlaying((p) => !p);
  }, [playing, timeMs, durationMs]);

  const activeIndex = useMemo(() => activeCueIndex(cues, timeMs), [cues, timeMs]);
  // A set, not one cue: a multi-speaker cue is one row per speaker (Billy's line and
  // Patty's answer over the same span), and every row of it is "the current cue".
  const active = useMemo(() => activeCues(cues, timeMs), [cues, timeMs]);
  const activeIds = useMemo(() => new Set(active.map((c) => c.id)), [active]);

  // ---- follow / auto-scroll ----------------------------------------------
  const listRef = useRef<HTMLDivElement>(null);
  // Every cue is in the list; only the rows in (and just outside) the viewport exist in
  // the DOM. A 1,668-cue episode is one continuous scroll — no window, no "N more"
  // buttons — and the scrollbar is proportional to the whole file. Rows are measured
  // after mount so two-line cues, exchanges and turn headers all take their real height.
  // MUST be referentially stable. The virtualizer memoizes its measurement options on
  // getItemKey's identity and fires a synchronous re-render when it changes; an inline
  // arrow here is a new function every render, so every render invalidated the memo and
  // scheduled another — React's "too many re-renders" on every asset (found live).
  const getItemKey = useCallback((i: number) => cues[i]?.id ?? i, [cues]);
  const virtualizer = useVirtualizer({
    count: cues.length,
    getScrollElement: () => listRef.current,
    estimateSize: () => ROW_ESTIMATE_PX,
    overscan: OVERSCAN,
    getItemKey,
  });
  // `virtualizer` is a new object every render, so it must not be a dependency: with it
  // the effect re-ran on each render, scrollToIndex set virtualizer state, and React
  // threw "too many re-renders" (found live). Hold the current instance in a ref and key
  // the effect on what actually changes. Re-run on `follow` too, so re-enabling follow
  // recentres without waiting for the next cue.
  const virtualizerRef = useRef(virtualizer);
  virtualizerRef.current = virtualizer;
  // In a gap between cues (or before the first) there is no active row; follow the
  // UPCOMING one instead, so Play at 0:00 brings the list to the top rather than leaving
  // it wherever the reader last scrolled until the first cue lands (found live).
  const followIndex = useMemo(() => {
    if (activeIndex >= 0) return activeIndex;
    const upcoming = cues.findIndex((c) => c.startMs >= timeMs);
    return upcoming >= 0 ? upcoming : cues.length - 1;
  }, [activeIndex, cues, timeMs]);
  useEffect(() => {
    if (!follow || followIndex < 0) return;
    // Always 'auto': the virtualizer does not support smooth scrolling with dynamically
    // measured rows (it warns, and a seek during the animation landed the list in the
    // wrong place — found live). Each follow step is one centred row, small enough to
    // read as continuous without an animation.
    virtualizerRef.current.scrollToIndex(followIndex, { align: 'center', behavior: 'auto' });
  }, [followIndex, follow]);

  // A USER scroll pauses follow. Decided from the input that causes the scroll
  // (wheel, touch, or a pointer on the list — which is how a scrollbar drag starts),
  // never from the scroll event itself: our own smooth scrollIntoView emits scroll
  // events for its whole duration, and a timer guessing which ones were "ours" was
  // wrong whenever a cue changed inside the window — at 2× that was most of the time,
  // so a wheel over the list left follow on and the list snapped straight back (found
  // live). Clicking a cue row re-enables follow through `seek`.
  const pauseFollow = () => {
    if (follow) setFollow(false);
  };

  // ---- keyboard ----------------------------------------------------------
  const onKeyDown = (e: React.KeyboardEvent) => {
    switch (e.key) {
      case ' ':
        e.preventDefault();
        togglePlay();
        break;
      case 'ArrowRight': {
        e.preventDefault();
        if (e.shiftKey) seek(timeMs + 5000);
        else {
          const n = nextGroupStart(cues, timeMs);
          if (n !== null) seek(n);
        }
        break;
      }
      case 'ArrowLeft': {
        e.preventDefault();
        if (e.shiftKey) seek(timeMs - 5000);
        else {
          const p = prevGroupStart(cues, timeMs);
          if (p !== null) seek(p);
        }
        break;
      }
      case 'Home':
        e.preventDefault();
        seek(0);
        break;
      case 'End':
        e.preventDefault();
        seek(durationMs);
        break;
      default:
    }
  };

  // ---- timeline pointer --------------------------------------------------
  const barRef = useRef<HTMLDivElement>(null);
  const scrubbingRef = useRef(false);
  const fractionFromEvent = (clientX: number) => {
    const rect = barRef.current?.getBoundingClientRect();
    if (!rect || rect.width === 0) return 0;
    return (clientX - rect.left) / rect.width;
  };
  const onBarPointerDown = (e: React.PointerEvent) => {
    scrubbingRef.current = true;
    (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
    seek(fractionToMs(fractionFromEvent(e.clientX), durationMs));
  };
  const onBarPointerMove = (e: React.PointerEvent) => {
    if (scrubbingRef.current) seek(fractionToMs(fractionFromEvent(e.clientX), durationMs));
  };
  const onBarPointerUp = () => {
    scrubbingRef.current = false;
  };

  // Hue by legend RANK, not by name hash. The marker bars hash the entity name so a
  // person keeps one colour across assets; but a hash over a 22-slot ramp collides
  // often enough that two of three speakers in one file landed on the same blue
  // (found live). A subtitle file's cast is small and fully known up front, so
  // rank-assign instead: the first ramp.length speakers are guaranteed distinct,
  // ordered by prominence (cue count) so the leads get the strongest hues.
  const speakerHue = useMemo(() => {
    const m = new Map<string, number>();
    legend.forEach(({ speaker }, i) => m.set(speaker, i));
    return m;
  }, [legend]);
  const speakerColor = useCallback(
    (speaker: string | null) => {
      const rank = speaker ? speakerHue.get(speaker) : undefined;
      return rank === undefined
        ? resolveEntityMarkerColor(SPEAKER_SPEC, palette, speaker)
        : resolveMarkerColor({ ...SPEAKER_SPEC, colorHue: rank }, palette);
    },
    [palette, speakerHue]
  );

  // ---- render states -----------------------------------------------------
  if (lane.isLoading && !proxy.text) {
    return (
      <div className={clsx('flex items-center justify-center h-full bg-surface', className)}>
        <p className="text-sm text-text-secondary">{t('PLAYER.LOADING')}</p>
      </div>
    );
  }

  if (cues.length === 0) {
    // Nothing parseable: show the raw proxy (still useful) or an honest empty state.
    if (proxy.text) {
      return (
        <div className={clsx('flex flex-col h-full bg-surface', className)}>
          <div className="px-4 py-2 border-b border-border text-xs text-text-secondary">
            {t('PLAYER.SUBTITLE.NO_CUES_RAW')}
          </div>
          <pre className="flex-1 overflow-auto p-4 text-sm font-mono text-text whitespace-pre-wrap">
            {proxy.text}
          </pre>
        </div>
      );
    }
    return (
      <div
        className={clsx(
          'flex flex-col items-center justify-center h-full p-8 bg-status-error-bg',
          className
        )}
      >
        <p className="text-status-error-text mb-2">{t('PLAYER.FAILED_TO_LOAD_FILE')}</p>
        <p className="text-sm text-text-secondary">
          {proxy.error ?? t('PLAYER.NO_PREVIEWABLE_FILE')}
        </p>
      </div>
    );
  }

  const step = rulerStepMs(durationMs);
  const ticks: number[] = [];
  for (let ms = 0; ms <= durationMs; ms += step) ticks.push(ms);

  return (
    <div
      className={clsx(
        'relative flex flex-col h-full rounded-b-xl overflow-hidden bg-surface',
        className
      )}
      onKeyDown={onKeyDown}
      tabIndex={0}
      role="application"
      aria-label={t('PLAYER.SUBTITLE.ARIA_LABEL', { name: asset.name })}
    >
      {/* Header: name, format, source badge, speaker legend */}
      <div className="flex items-center justify-between gap-3 px-4 py-2 border-b border-border">
        <div className="flex items-center gap-2 min-w-0">
          <span className="text-sm font-medium text-text truncate">{asset.name}</span>
          <span className="px-2 py-0.5 text-xs rounded uppercase bg-overlay-light text-text-secondary">
            {asset.proxyFormat ?? 'subtitle'}
          </span>
          {source === 'proxy' && (
            <span
              className="px-2 py-0.5 text-xs rounded bg-status-warning-bg text-status-warning-text"
              title={t('PLAYER.SUBTITLE.SOURCE_PROXY_HINT')}
            >
              {t('PLAYER.SUBTITLE.SOURCE_PROXY')}
            </span>
          )}
        </div>
        <div className="flex items-center gap-1">
          {/* Off is the state that needs attention (the list is no longer where the
              audio is), so THAT is the highlighted one; on is the quiet default. */}
          <Button
            variant={follow ? 'ghost' : 'primary'}
            size="sm"
            onPress={() => setFollow((f) => !f)}
            aria-pressed={follow}
            aria-label={follow ? t('PLAYER.SUBTITLE.FOLLOW_ON') : t('PLAYER.SUBTITLE.FOLLOW_OFF')}
          >
            {follow ? <Pin className="w-4 h-4" /> : <PinOff className="w-4 h-4" />}
            <span className="text-xs">
              {follow ? t('PLAYER.SUBTITLE.FOLLOW') : t('PLAYER.SUBTITLE.RESUME_FOLLOW')}
            </span>
          </Button>
          <Button
            variant="ghost"
            size="sm"
            onPress={() => setShowRaw((r) => !r)}
            aria-pressed={showRaw}
            aria-label={t('PLAYER.TEXT_VIEW_RAW')}
          >
            <FileCode className="w-4 h-4" />
            <span className="text-xs">{t('PLAYER.TEXT_VIEW_RAW')}</span>
          </Button>
        </div>
      </div>

      {legend.length > 0 && (
        <div className="flex flex-wrap items-center gap-2 px-4 py-1.5 border-b border-border/60">
          <span className="text-[10px] uppercase tracking-wide text-text-tertiary">
            {t('PLAYER.SUBTITLE.SPEAKERS', { count: legend.length })}
          </span>
          {/* A chip is a NAVIGATION control: it seeks to that speaker's next cue after the
              playhead and wraps — the same gesture as the finding chips below it. An SDH
              deliverable can carry 45 speakers (found live: the legend alone was 173 px),
              so past LEGEND_COLLAPSE the tail folds behind a "+N more" toggle; the ranked
              order means what folds is the bit parts. */}
          {(legendExpanded ? legend : legend.slice(0, LEGEND_COLLAPSE)).map(
            ({ speaker, cueCount }) => {
              const isActiveSpeaker = active.some((c) => c.speaker === speaker);
              return (
                <button
                  key={speaker}
                  type="button"
                  onClick={() => seek(nextSpeakerCueMs(speaker))}
                  className={clsx(
                    'inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-xs',
                    'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary',
                    isActiveSpeaker
                      ? 'bg-overlay-light text-text ring-1 ring-primary/40'
                      : 'bg-overlay-light text-text hover:ring-1 hover:ring-border'
                  )}
                  title={t('PLAYER.SUBTITLE.SPEAKER_JUMP', { speaker, count: cueCount })}
                >
                  <span
                    aria-hidden="true"
                    className="inline-block w-2.5 h-2.5 rounded-full"
                    style={{ backgroundColor: speakerColor(speaker) }}
                  />
                  {speaker}
                  <span className="font-mono tabular-nums text-text-tertiary">{cueCount}</span>
                </button>
              );
            }
          )}
          {legend.length > LEGEND_COLLAPSE && (
            <button
              type="button"
              onClick={() => setLegendExpanded((v) => !v)}
              className="text-xs text-text-secondary hover:text-text underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary rounded"
              aria-expanded={legendExpanded}
            >
              {legendExpanded
                ? t('PLAYER.SUBTITLE.SPEAKERS_LESS')
                : t('PLAYER.SUBTITLE.SPEAKERS_MORE', { count: legend.length - LEGEND_COLLAPSE })}
            </button>
          )}
        </div>
      )}

      {/* Validation strip — the subtitle.summary block written by subtitle-parse */}
      {summary && summary.validationStatus !== 'ok' && (
        <div
          className={clsx(
            'flex items-center gap-2 px-4 py-1.5 border-b border-border/60 text-xs',
            summary.errorCount > 0 ? 'bg-status-error-bg' : 'bg-status-warning-bg'
          )}
          role="region"
          aria-label={t('PLAYER.SUBTITLE.VALIDATION_ARIA')}
        >
          <AlertTriangle
            className={clsx(
              'w-3.5 h-3.5 shrink-0',
              summary.errorCount > 0 ? 'text-status-error-text' : 'text-status-warning-text'
            )}
            aria-hidden="true"
          />
          <span className="shrink-0 font-medium text-text">
            {t('PLAYER.SUBTITLE.VALIDATION_COUNTS', {
              errors: summary.errorCount,
              warnings: summary.warningCount,
            })}
          </span>
          {/* One chip per finding CODE, not per finding: a real broadcast deliverable
              carries hundreds (360 reading-speed warnings on a 70-minute episode), and a
              chip each is an unreadable strip. Each chip steps to the next occurrence
              after the playhead and wraps, so the whole set stays reachable. */}
          <div className="flex gap-1 overflow-x-auto min-w-0">
            {findingGroups.map((g) => (
              <button
                key={g.code}
                type="button"
                onClick={() => seek(nextFindingMs(g.code))}
                title={g.sampleMessage}
                className={clsx(
                  'shrink-0 inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary',
                  g.severity === 'error'
                    ? 'bg-status-error-text/15 text-status-error-text'
                    : 'bg-status-warning-text/15 text-status-warning-text'
                )}
              >
                <span>{findingLabel(t, g.code)}</span>
                {g.count > 1 ? (
                  <span className="font-mono tabular-nums opacity-80">{g.count}</span>
                ) : (
                  <span className="font-mono tabular-nums opacity-80">
                    {formatCueTime(g.items[0].atMs)}
                  </span>
                )}
              </button>
            ))}
          </div>
        </div>
      )}
      {summary?.validationStatus === 'ok' && (
        <div className="px-4 py-1 border-b border-border/60 text-[11px] text-status-success-text">
          {t('PLAYER.SUBTITLE.VALIDATION_OK', { count: summary.cueCount ?? cues.length })}
        </div>
      )}

      {/* Cue list (or raw) */}
      {showRaw && proxy.text ? (
        <pre className="flex-1 overflow-auto p-4 text-sm font-mono text-text whitespace-pre-wrap">
          {proxy.text}
        </pre>
      ) : (
        <div
          ref={listRef}
          onWheel={pauseFollow}
          onTouchMove={pauseFollow}
          onPointerDown={pauseFollow}
          className="flex-1 overflow-auto px-4 py-6"
          aria-live="off"
        >
          <ol className="relative max-w-3xl mx-auto" style={{ height: virtualizer.getTotalSize() }}>
            {virtualizer.getVirtualItems().map((row) => {
              const cue = cues[row.index];
              const isActive = activeIds.has(cue.id);
              return (
                <li
                  key={row.key}
                  ref={virtualizer.measureElement}
                  data-index={row.index}
                  className="absolute left-0 right-0 pb-1"
                  style={{ transform: `translateY(${row.start}px)` }}
                >
                  <CueRow
                    cue={cue}
                    isActive={isActive}
                    isPast={!isActive && cue.endMs <= timeMs}
                    isTurn={isTurnStart(cues, cue.index)}
                    color={speakerColor(cue.speaker)}
                    onSeek={seek}
                  />
                </li>
              );
            })}
          </ol>
        </div>
      )}

      {/* Transport + timeline */}
      <div className="border-t border-border bg-surface px-4 py-2 space-y-2">
        <div className="flex items-center gap-2">
          <Button
            variant="ghost"
            size="icon"
            onPress={() => {
              const p = prevGroupStart(cues, timeMs);
              if (p !== null) seek(p);
            }}
            aria-label={t('PLAYER.SUBTITLE.PREV_CUE')}
          >
            <ChevronLeft className="w-4 h-4" />
          </Button>
          <Button
            variant="primary"
            size="icon"
            onPress={togglePlay}
            aria-label={playing ? t('PLAYER.PAUSE') : t('PLAYER.PLAY')}
          >
            {playing ? <Pause className="w-4 h-4" /> : <Play className="w-4 h-4" />}
          </Button>
          <Button
            variant="ghost"
            size="icon"
            onPress={() => {
              const n = nextGroupStart(cues, timeMs);
              if (n !== null) seek(n);
            }}
            aria-label={t('PLAYER.SUBTITLE.NEXT_CUE')}
          >
            <ChevronRight className="w-4 h-4" />
          </Button>
          <span className="font-mono text-xs tabular-nums text-text ml-1">
            {formatCueTime(timeMs)}
            <span className="text-text-tertiary"> / {formatCueTime(durationMs)}</span>
          </span>
          <div
            className="ml-auto flex items-center gap-1"
            role="group"
            aria-label={t('PLAYER.SUBTITLE.SPEED')}
          >
            {SPEEDS.map((s) => (
              <button
                key={s}
                type="button"
                onClick={() => setSpeed(s)}
                aria-pressed={speed === s}
                className={clsx(
                  'px-2 py-0.5 rounded text-xs tabular-nums',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary',
                  speed === s
                    ? 'bg-primary text-text-on-primary'
                    : 'text-text-secondary hover:bg-overlay-light'
                )}
              >
                {s}×
              </button>
            ))}
          </div>
          <span className="text-xs text-text-tertiary tabular-nums">
            {t('PLAYER.SUBTITLE.CUE_POSITION', {
              current: activeIndex < 0 ? 0 : activeIndex + 1,
              total: cues.length,
            })}
          </span>
        </div>

        <div
          ref={barRef}
          role="slider"
          tabIndex={0}
          aria-label={t('PLAYER.SUBTITLE.TIMELINE')}
          aria-valuemin={0}
          aria-valuemax={durationMs}
          aria-valuenow={Math.round(timeMs)}
          aria-valuetext={formatCueTime(timeMs)}
          onPointerDown={onBarPointerDown}
          onPointerMove={onBarPointerMove}
          onPointerUp={onBarPointerUp}
          onPointerCancel={onBarPointerUp}
          className={clsx(
            'relative h-9 rounded-md bg-overlay-light cursor-pointer select-none touch-none',
            'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
          )}
        >
          {/* cue density blocks, coloured by speaker */}
          {cues.map((c) => (
            <span
              key={c.id}
              aria-hidden="true"
              className="absolute top-2 bottom-3 rounded-sm opacity-80"
              style={{
                left: `${msToFraction(c.startMs, durationMs) * 100}%`,
                width: `${Math.max(0.15, ((c.endMs - c.startMs) / Math.max(durationMs, 1)) * 100)}%`,
                backgroundColor: speakerColor(c.speaker),
              }}
            />
          ))}
          {/* finding markers */}
          {findingTicks.map((f, i) => (
            <span
              key={`m-${f.code}-${f.cue}-${i}`}
              aria-hidden="true"
              className={clsx(
                'absolute top-0 w-1 h-1.5 rounded-b-sm',
                f.severity === 'error' ? 'bg-status-error-text' : 'bg-status-warning-text'
              )}
              style={{ left: `calc(${msToFraction(f.atMs, durationMs) * 100}% - 2px)` }}
            />
          ))}
          {/* ruler */}
          {ticks.map((ms) => (
            <span
              key={ms}
              aria-hidden="true"
              className="absolute bottom-0 text-[9px] text-text-tertiary tabular-nums -translate-x-1/2"
              style={{ left: `${msToFraction(ms, durationMs) * 100}%` }}
            >
              {formatCueTime(ms).replace(/\.\d{3}$/, '')}
            </span>
          ))}
          {/* playhead */}
          <span
            aria-hidden="true"
            className="absolute top-0 bottom-0 w-0.5 bg-primary shadow-[0_0_0_1px_var(--surface-bg)]"
            style={{ left: `${msToFraction(timeMs, durationMs) * 100}%` }}
          />
        </div>
      </div>

      {source === 'proxy' && laneCues.length === 0 && lane.isError && (
        <div className="flex items-center gap-2 px-4 py-1.5 text-xs text-status-warning-text bg-status-warning-bg border-t border-border">
          <AlertTriangle className="w-3.5 h-3.5" aria-hidden="true" />
          {t('PLAYER.SUBTITLE.LANE_UNAVAILABLE')}
        </div>
      )}
    </div>
  );
}
