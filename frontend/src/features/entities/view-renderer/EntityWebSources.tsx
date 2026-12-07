/**
 * EntityWebSources — the web pages that confirmed a web-verified entity's name and type.
 *
 * Reads the flat `webSources` / `webSearchedAt` metadata keys the web-verified
 * lower-third pipeline writes at creation, from the entity the page already
 * loaded: no extra request. Renders nothing for an entity without sources, which
 * is every entity created any other way.
 *
 * The values are untrusted metadata. `readWebSources` keeps only http(s) URLs,
 * so every `href` below is one of those; titles and sites render as plain text.
 */

import { useI18n } from '@/i18n';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { formatDate } from '@/shared/utils/format';
import { readWebSearchedAt, readWebSources } from './webSources';

export interface EntityWebSourcesProps {
  metadata?: Record<string, unknown> | null;
  entityId?: string;
  className?: string;
  'data-testid'?: string;
}

/*
  `FeatureErrorBoundary` treats a falsy `fallback` as "use the default error card",
  so an empty fragment is what makes a malformed value render nothing instead of a
  card in the middle of the header.
*/
const RENDER_NOTHING = <></>;

function WebSourcesList({
  metadata,
  entityId,
  className,
  'data-testid': testId = 'entity-web-sources',
}: EntityWebSourcesProps) {
  const { t } = useI18n(['entities']);
  const sources = readWebSources(metadata, entityId);
  if (sources.length === 0) return null;
  const searchedAt = readWebSearchedAt(metadata);
  return (
    <section className={className} data-testid={testId}>
      <h2 className="text-[11.5px] font-semibold text-text-secondary">
        {t('DETAIL.WEB_SOURCES.TITLE')}
      </h2>
      {searchedAt ? (
        <p className="text-[11.5px] text-text-tertiary" data-testid={`${testId}-checked-on`}>
          {t('DETAIL.WEB_SOURCES.CHECKED_ON', { date: formatDate(searchedAt) })}
        </p>
      ) : null}
      <ul className="mt-1 space-y-1">
        {sources.map((source) => (
          <li key={source.url} className="text-[11.5px]" data-testid={`${testId}-row`}>
            <a
              href={source.url}
              target="_blank"
              rel="noopener noreferrer nofollow"
              aria-label={t('DETAIL.WEB_SOURCES.OPEN', { title: source.title })}
              className="text-primary hover:underline"
            >
              {source.title}
            </a>
            <span className="block text-text-tertiary">
              {source.site}
              {source.publishedAt
                ? ` · ${t('DETAIL.WEB_SOURCES.PUBLISHED', { date: formatDate(source.publishedAt) })}`
                : null}
            </span>
          </li>
        ))}
      </ul>
    </section>
  );
}

export function EntityWebSources(props: EntityWebSourcesProps) {
  return (
    <FeatureErrorBoundary feature="EntityWebSources" fallback={RENDER_NOTHING}>
      <WebSourcesList {...props} />
    </FeatureErrorBoundary>
  );
}
