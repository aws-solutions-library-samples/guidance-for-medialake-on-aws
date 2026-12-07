/**
 * TechnicalTable — the technical shape as rows: one Video row from `technical.video`,
 * one row per `audio` entry and one per `text` entry.
 *
 * Rendered for ANY representation with the shape, so a probed file and a live rendition
 * read the same. An audio row marks "Dialogue" only when a channel DECLARES it, and its
 * per-channel list says where each content came from ("declared"). Provider facts on an
 * entry render beneath it through {@link ProviderDetails}.
 */

import { memo, useState, type ReactNode } from 'react';
import { clsx } from 'clsx';
import { ChevronRight, MessageSquareText } from 'lucide-react';
import { useI18n } from '@/i18n';
import type { ChannelDetail, TechnicalEntry, TechnicalShape } from '../../../types/asset.types';
import { ProviderDetails } from './ProviderDetails';
import {
  audioSummary,
  entryBitRate,
  entryCodec,
  hasDialogue,
  segmentDuration,
  videoSummary,
} from './technical-model';

const pillClass =
  'inline-flex items-center gap-1 rounded-full border px-1.5 py-0.5 text-[9px] font-bold uppercase whitespace-nowrap';

export interface TechnicalTableProps {
  shape: TechnicalShape;
  /** Names a component for the "In {component}" cell; the id is used otherwise. */
  componentName?: (componentId: string) => string;
}

function EntryRow({
  kind,
  title,
  entry,
  componentName,
  children,
}: {
  kind: string;
  title: string;
  entry: TechnicalEntry;
  componentName?: (componentId: string) => string;
  children?: ReactNode;
}) {
  const { t } = useI18n(['assets']);
  const codec = entryCodec(entry);
  const bitRate = entryBitRate(entry);
  const component = entry.componentId
    ? (componentName?.(entry.componentId) ?? entry.componentId)
    : null;
  return (
    <div
      className="flex flex-col gap-0.5 border-t border-border/40 py-1.5 first:border-t-0"
      data-testid={`technical-row-${kind}`}
    >
      <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
        <span className="text-[9px] font-semibold uppercase tracking-wide text-text-tertiary">
          {title}
        </span>
        {entry.label && (
          <span className="truncate text-[11px] text-text-secondary">{entry.label}</span>
        )}
      </div>
      <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11px] text-text-secondary">
        {children}
        {codec && <span className="font-mono text-[10px] text-text-tertiary">{codec}</span>}
        {bitRate && (
          <span title={t('DETAIL.SHELL.FILES.TECHNICAL.BIT_RATE')}>
            {t('DETAIL.SHELL.FILES.TECHNICAL.BIT_RATE')} {bitRate}
          </span>
        )}
        {component && (
          <span className="text-text-tertiary">
            {t('DETAIL.SHELL.FILES.TECHNICAL.IN_COMPONENT', { component })}
          </span>
        )}
      </div>
      {entry.providerFacts && <ProviderDetails facts={entry.providerFacts} compact />}
    </div>
  );
}

function ChannelList({ detail }: { detail: ChannelDetail[] }) {
  const { t } = useI18n(['assets']);
  const [open, setOpen] = useState(false);
  const sorted = [...detail].sort((a, b) => a.index - b.index);
  return (
    <div className="flex flex-col">
      <button
        type="button"
        onClick={() => setOpen((value) => !value)}
        aria-expanded={open}
        className={clsx(
          'flex items-center gap-1 self-start rounded-sm text-[10px] font-semibold text-text-secondary',
          'hover:text-text focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
        )}
        data-testid="technical-channels-toggle"
      >
        <ChevronRight
          size={10}
          aria-hidden="true"
          className={clsx('transition-transform duration-150', open && 'rotate-90')}
        />
        {t('DETAIL.SHELL.FILES.TECHNICAL.CHANNELS')}
      </button>
      {open && (
        <ul className="mt-0.5 flex flex-col gap-0.5 pl-3" data-testid="technical-channels">
          {sorted.map((channel) => (
            <li key={channel.index} className="flex flex-wrap items-center gap-2 text-[10px]">
              <span className="font-mono text-text-tertiary">{channel.index + 1}</span>
              {channel.position && (
                <span className="font-mono text-text-secondary">{channel.position}</span>
              )}
              {channel.label && <span className="text-text-secondary">{channel.label}</span>}
              {channel.content && (
                <span className="text-text">
                  {t(`DETAIL.SHELL.FILES.TECHNICAL.CONTENT_${channel.content.toUpperCase()}`)}
                  <span className="ml-1 text-text-tertiary">
                    ·{' '}
                    {channel.contentSource === 'declared'
                      ? t('DETAIL.SHELL.FILES.TECHNICAL.DECLARED')
                      : t('DETAIL.SHELL.FILES.TECHNICAL.DETECTED')}
                  </span>
                </span>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export const TechnicalTable = memo(function TechnicalTable({
  shape,
  componentName,
}: TechnicalTableProps) {
  const { t } = useI18n(['assets']);
  const segment = segmentDuration(shape);
  return (
    <section className="mt-2 border-t border-border/60 pt-2" data-testid="technical-table">
      <h5 className="text-[9px] font-extrabold uppercase tracking-widest text-text-tertiary">
        {t('DETAIL.SHELL.FILES.TECHNICAL.TITLE')}
      </h5>
      <div className="mt-1 flex flex-col">
        {shape.video && (
          <EntryRow
            kind="video"
            title={t('DETAIL.SHELL.FILES.TECHNICAL.VIDEO')}
            entry={shape.video}
            componentName={componentName}
          >
            {videoSummary(shape.video) && <span>{videoSummary(shape.video)}</span>}
          </EntryRow>
        )}
        {(shape.audio ?? []).map((audio, index) => (
          <EntryRow
            key={`audio-${audio.trackId ?? index}`}
            kind="audio"
            title={t('DETAIL.SHELL.FILES.TECHNICAL.AUDIO')}
            entry={audio}
            componentName={componentName}
          >
            {audioSummary(audio) && <span>{audioSummary(audio)}</span>}
            {audio.language && <span className="uppercase">{audio.language}</span>}
            {audio.default && (
              <span className={clsx(pillClass, 'border-border bg-surface text-text-secondary')}>
                {t('DETAIL.SHELL.FILES.TECHNICAL.DEFAULT')}
              </span>
            )}
            {hasDialogue(audio) && (
              <span
                className={clsx(pillClass, 'border-primary/40 bg-primary/10 text-primary')}
                data-testid="technical-dialogue"
              >
                <MessageSquareText size={9} aria-hidden="true" />
                {t('DETAIL.SHELL.FILES.TECHNICAL.DIALOGUE')}
              </span>
            )}
            {(audio.channelsDetail?.length ?? 0) > 0 && (
              <ChannelList detail={audio.channelsDetail ?? []} />
            )}
          </EntryRow>
        ))}
        {(shape.text ?? []).map((text, index) => (
          <EntryRow
            key={`text-${text.trackId ?? index}`}
            kind="text"
            title={t('DETAIL.SHELL.FILES.TECHNICAL.TEXT')}
            entry={text}
            componentName={componentName}
          >
            {text.language && <span className="uppercase">{text.language}</span>}
          </EntryRow>
        ))}
        {segment !== null && (
          <div className="flex items-center gap-2 border-t border-border/40 py-1.5 text-[11px] text-text-secondary">
            <span className="text-[9px] font-semibold uppercase tracking-wide text-text-tertiary">
              {t('DETAIL.SHELL.FILES.TECHNICAL.SEGMENT_DURATION')}
            </span>
            <span>{`${Number(segment.toFixed(3))} s`}</span>
          </div>
        )}
      </div>
    </section>
  );
});
