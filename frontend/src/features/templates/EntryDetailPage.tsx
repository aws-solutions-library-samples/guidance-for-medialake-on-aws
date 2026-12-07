/**
 * Catalog entry detail — what it creates, what it requires, whether it can run here.
 *
 * Two things are read straight from the server and never recomputed: the
 * **eligibility** decision and the **resolved** contents of a release.
 * "Resolved" is load-bearing — a release's resource versions were resolved once at
 * publish time and are immutable, so re-resolving a SemVer range here would
 * be inventing a second answer to a question that already has one.
 *
 * Mono discipline: identifiers, versions and variable names are set in
 * mono because a user copies them or matches them against an API response. Prose,
 * descriptions and button labels are not.
 *
 * Focus moves to the page heading on arrival, so a keyboard or
 * screen-reader user lands on what the page is about rather than at the top of the
 * app shell.
 */
import type { ReactNode } from 'react';
import { Link, useNavigate } from '@tanstack/react-router';
import { useEffect, useMemo, useRef, useState } from 'react';

import { surfaceClasses } from '@/config/surface';
import { useI18n } from '@/i18n';
import { toKeySegment } from '@/i18n/keySegment';
import {
  Breadcrumbs,
  Button,
  Chip,
  type ChipVariant,
  Select,
  SelectItem,
  Spinner,
} from '@/shared/components/ui/primitives';
import { MarkdownBody } from '@/shared/components/ui/markdown';
import { formatDateTime, formatReleaseDate } from '@/shared/utils';

import { useEntryDetail, useReleaseDetail, type EntryPlane } from './api';
import { CatalogBadges, EmptyCell } from './components/CatalogBadges';
import { EligibilityBanner } from './components/EligibilityBanner';
import type {
  CatalogEntry,
  EntryDetail,
  ImportedEntrySummary,
  ReleaseDetail,
  ReleaseSummary,
} from './types';

interface EntryDetailPageProps {
  plane: EntryPlane;
  entryId: string;
}

export function EntryDetailPage({ plane, entryId }: EntryDetailPageProps) {
  const { t } = useI18n(['templates', 'common']);
  const navigate = useNavigate();
  const headingRef = useRef<HTMLHeadingElement>(null);
  const [selectedVersion, setSelectedVersion] = useState<string | null>(null);

  const entry = useEntryDetail(plane, entryId);
  const releases = entry.data?.releases ?? [];

  // The server orders releases newest-first, so the head is the default without
  // the page comparing versions itself.
  const version = selectedVersion ?? releases[0]?.version ?? null;
  const release = useReleaseDetail(plane, entryId, version);

  // Keyed on the entry id so a navigation *between* entries also moves
  // focus, not only the first arrival.
  useEffect(() => {
    headingRef.current?.focus();
  }, [entryId]);

  const crumbs = useMemo(
    () => [
      { label: t('templates:BREADCRUMBS.WORKFLOWS'), to: '/workflows/templates' },
      { label: t('templates:CATALOG.TITLE'), to: '/workflows/templates' },
      { label: entry.data?.name ?? entryId },
    ],
    [t, entry.data?.name, entryId]
  );

  if (entry.isLoading) {
    return (
      <div className="flex items-center gap-2 p-6 text-sm">
        <Spinner size="sm" />
        <span className="text-text-secondary">{t('common:STATUS.LOADING')}</span>
      </div>
    );
  }

  if (entry.isError || !entry.data) {
    return (
      <div role="alert" className="p-6 text-sm">
        <p className="text-text font-medium">{t('templates:DETAIL.NOT_FOUND_TITLE')}</p>
        <p className="text-text-secondary mt-1">{t('templates:DETAIL.NOT_FOUND_BODY')}</p>
      </div>
    );
  }

  const data = entry.data;
  // Eligibility for the *selected release* when it has loaded — a release can be
  // ineligible while its entry is fine (a newer release may need a newer platform).
  const eligibility = release.data?.eligibility ?? data.eligibility;

  return (
    <div className="mx-auto max-w-[1080px] space-y-5 p-6">
      <Breadcrumbs aria-label={t('templates:BREADCRUMBS.LABEL')} items={crumbs} />

      <header className="space-y-2">
        <h1
          ref={headingRef}
          // Programmatically focusable without entering the tab order.
          tabIndex={-1}
          className="text-text text-2xl font-bold outline-none"
        >
          {data.name}
        </h1>
        <div className="flex flex-wrap items-center gap-2">
          <Chip size="sm" variant="soft">
            {t(`templates:CATALOG.DOC_TYPE.${toKeySegment(plane)}`, { defaultValue: plane })}
          </Chip>
          {version && (
            <Chip size="sm" variant="soft" className="font-mono tabular-nums">
              {version}
            </Chip>
          )}
          <CatalogBadges entry={data as unknown as CatalogEntry} />
        </div>
        {data.description && <p className="text-text-secondary text-sm">{data.description}</p>}
        <Provenance release={release.data} />
      </header>

      <EligibilityBanner eligibility={eligibility} />

      <ImportedResources record={data.importedEntry} />

      <div className="flex flex-wrap items-end gap-3">
        <ReleasePicker
          releases={releases}
          selected={version}
          onSelect={setSelectedVersion}
          label={t('templates:DETAIL.RELEASE_LABEL')}
          emptyLabel={t('templates:DETAIL.NO_RELEASES')}
        />
        {/* The path into UJ-1: preview-then-import the SELECTED release. Withheld —
            not disabled — when the server said the entry is not importable:
            the banner above already explains why, and a greyed button
            beside an explanation is a second, mute copy of it. */}
        {version && eligibility.importable && (
          <Button
            variant="primary"
            onPress={() =>
              void navigate({
                to: '/workflows/templates/$entryId/import' as string,
                params: { entryId } as Record<string, string>,
                search: { plane, version } as Record<string, string>,
              })
            }
          >
            {t('templates:DETAIL.IMPORT_CTA', { version })}
          </Button>
        )}
      </div>

      {release.isLoading && (
        <div className="flex items-center gap-2 text-sm">
          <Spinner size="sm" />
          <span className="text-text-secondary">{t('common:STATUS.LOADING')}</span>
        </div>
      )}

      {data.readmeMarkdown?.trim() && (
        <Card title={t('templates:DETAIL.ABOUT')}>
          <MarkdownBody compact>{data.readmeMarkdown}</MarkdownBody>
        </Card>
      )}

      {release.data && (
        <>
          <ReleaseNotesCard release={release.data} />
          <ResolvedResourcesCard release={release.data} />
          <VariablesCard release={release.data} />
          <BindingsCard release={release.data} />
        </>
      )}
    </div>
  );
}

// Sections

function Card({
  title,
  hint,
  children,
}: {
  title: ReactNode;
  hint?: string;
  children: React.ReactNode;
}) {
  return (
    <section className={surfaceClasses('card')}>
      <header className="flex items-baseline justify-between gap-3 border-b border-[var(--surface-border)] px-4 py-3">
        <h2 className="text-text text-sm font-semibold">{title}</h2>
        {hint && <span className="text-text-secondary text-xs tabular-nums">{hint}</span>}
      </header>
      <div className="p-4">{children}</div>
    </section>
  );
}

/**
 * The path from "you already have this" to the resources themselves.
 *
 * The link goes to the **import job**, not to a synthesized list of destination deep
 * links. The job's page already enumerates every resource it created with its runtime
 * id and its per-resource status, and it stays right when a resource is deleted —
 * whereas a link built here from a runtime id would 404 silently once the tenant
 * removed the pipeline, which is precisely the state this section exists to explain.
 *
 * Rendered only when the record exists **and** something is live: an entry whose
 * resources were all deleted has an import history but nothing to visit, and offering
 * a path to nothing is worse than offering none.
 *
 * It also says plainly what `Import` will do here, which it previously did not. The
 * section knew the tenant already ran the entry and then offered an unqualified
 * `Import` alongside — which produces a *second* independent resource and leaves the
 * original flagged `update_available` forever (observed live: pipeline count 10 → 12,
 * old row still stale). It had the information to warn and did not use it. The update
 * path is the honest way to change a version of something already running, and it is
 * named here rather than left for the user to infer from a chip.
 */
function ImportedResources({ record }: { record?: ImportedEntrySummary }) {
  const { t } = useI18n('templates');
  if (!record?.imported) return null;

  return (
    <section className={`${surfaceClasses('raised')} flex flex-col gap-2 p-3`}>
      <div className="flex flex-wrap items-center gap-3">
        <p className="text-text text-sm">
          {t('templates:DETAIL.IMPORTED.SUMMARY', {
            count: record.liveResourceCount,
            destinations: record.destinations.join(', '),
          })}
        </p>
        <Link
          to="/workflows/templates/imports/$jobId"
          params={{ jobId: record.lastJobId }}
          className="text-text text-sm underline underline-offset-2"
        >
          {t('templates:DETAIL.IMPORTED.VIEW_JOB')}
        </Link>
        <span className="text-text-secondary text-xs">
          {t('templates:DETAIL.IMPORTED.LAST_IMPORTED')}{' '}
          <span>{formatDateTime(record.lastImportedAt || record.firstImportedAt)}</span>
        </span>
      </div>
      <p className="text-text-secondary text-xs">
        {t('templates:DETAIL.IMPORTED.IMPORT_ADDS_ACOPY')}
      </p>
    </section>
  );
}

function Provenance({ release }: { release?: ReleaseDetail }) {
  const { t } = useI18n('templates');
  if (!release) return null;

  const checksum = release.manifestChecksumSha256 || release.checksumSha256;
  return (
    <p className="text-text-secondary flex flex-wrap items-center gap-x-3 gap-y-1 text-xs">
      <span>
        {t('templates:DETAIL.RELEASED_AT')}{' '}
        {release.releasedAt ? (
          // A date is prose, not an identifier — localized, not mono.
          <span>{formatReleaseDate(release.releasedAt)}</span>
        ) : (
          <EmptyCell />
        )}
      </span>
      <span>
        {t('templates:DETAIL.SOURCE_COMMIT')}{' '}
        {release.sourceCommitSha ? (
          <span className="font-mono">{release.sourceCommitSha}</span>
        ) : (
          <EmptyCell />
        )}
      </span>
      <span>
        {t('templates:DETAIL.CHECKSUM')}{' '}
        {checksum ? <span className="font-mono">{checksum}</span> : <EmptyCell />}
      </span>
    </p>
  );
}

interface ReleasePickerProps {
  releases: ReleaseSummary[];
  selected: string | null;
  onSelect: (version: string) => void;
  label: string;
  emptyLabel: string;
}

function ReleasePicker({ releases, selected, onSelect, label, emptyLabel }: ReleasePickerProps) {
  if (releases.length === 0) {
    return <p className="text-text-secondary text-sm">{emptyLabel}</p>;
  }

  const items = releases.map((r) => ({
    id: r.version,
    label: r.version,
    releasedAt: r.releasedAt,
    changeKind: r.changeKind ?? '',
    breaking: r.breaking ?? false,
  }));
  return (
    <Select<(typeof items)[number]>
      label={label}
      items={items}
      selectedKey={selected}
      onSelectionChange={(key) => onSelect(String(key))}
      className="max-w-[320px]"
    >
      {(item) => (
        <SelectItem id={item.id} textValue={item.label}>
          <span className="font-mono tabular-nums">{item.label}</span>
          {item.releasedAt && (
            // When it shipped, beside what it is — localized.
            <span className="text-text-secondary ml-2 text-xs">
              {formatReleaseDate(item.releasedAt)}
            </span>
          )}
          {/* What kind of change: a dependency-bump has no body change, which reads as
              a bug unless it is labelled. */}
          {item.changeKind && <ChangeKindChip kind={item.changeKind} breaking={item.breaking} />}
        </SelectItem>
      )}
    </Select>
  );
}

function ChangeKindChip({ kind, breaking }: { kind: string; breaking?: boolean }) {
  const { t } = useI18n('templates');
  const variant: ChipVariant =
    breaking || kind === 'breaking'
      ? 'danger'
      : kind === 'dependency-bump'
        ? 'default'
        : kind === 'fix'
          ? 'warning'
          : 'success';
  return (
    <Chip variant={variant} className="ml-2">
      {t(`templates:DETAIL.CHANGE_KIND.${toKeySegment(kind)}`)}
    </Chip>
  );
}

function ReleaseNotesCard({ release }: { release: ReleaseDetail }) {
  const { t } = useI18n('templates');
  const kind = release.changeKind ?? '';
  return (
    <Card
      title={
        <span className="flex items-center">
          {t('templates:DETAIL.RELEASE_NOTES')}
          {kind && <ChangeKindChip kind={kind} breaking={release.breaking} />}
        </span>
      }
    >
      {release.releaseNotes ? (
        <MarkdownBody compact>{release.releaseNotes}</MarkdownBody>
      ) : (
        <p className="text-text-secondary text-sm">{t('templates:DETAIL.NO_RELEASE_NOTES')}</p>
      )}
      {kind === 'dependency-bump' && (
        <p className="text-text-secondary mt-2 text-xs">
          {t('templates:DETAIL.DEPENDENCY_BUMP_HINT')}
        </p>
      )}
    </Card>
  );
}

function ResolvedResourcesCard({ release }: { release: ReleaseDetail }) {
  const { t } = useI18n('templates');
  const resources = release.resolvedResources ?? [];
  const edges = release.dependencyEdges ?? [];

  // Dependencies are shown against the resource that declares them, so "what does
  // this create" and "in what order" read as one answer rather than two lists.
  const requiredBy = new Map<string, string[]>();
  for (const edge of edges) {
    requiredBy.set(edge.from, [...(requiredBy.get(edge.from) ?? []), edge.to]);
  }

  if (resources.length === 0) {
    return (
      <Card title={t('templates:DETAIL.RESOURCES')}>
        <p className="text-text-secondary text-sm">{t('templates:DETAIL.SINGLE_RESOURCE')}</p>
      </Card>
    );
  }

  return (
    <Card
      title={t('templates:DETAIL.RESOURCES')}
      hint={t('templates:DETAIL.RESOURCE_COUNT', { amount: resources.length })}
    >
      <table className="w-full text-left text-[13px]">
        <thead className="text-text-secondary text-[11px] font-semibold tracking-wide uppercase">
          <tr>
            <th scope="col" className="py-1.5 pr-3">
              {t('templates:DETAIL.COLUMNS.RESOURCE')}
            </th>
            <th scope="col" className="py-1.5 pr-3">
              {t('templates:DETAIL.COLUMNS.KIND')}
            </th>
            <th scope="col" className="py-1.5 pr-3">
              {t('templates:DETAIL.COLUMNS.DECLARED_RANGE')}
            </th>
            <th scope="col" className="py-1.5">
              {t('templates:DETAIL.COLUMNS.RESOLVED_VERSION')}
            </th>
          </tr>
        </thead>
        <tbody>
          {resources.map((resource) => {
            const requires = requiredBy.get(resource.resourceLogicalId) ?? [];
            return (
              <tr key={resource.resourceLogicalId} className="align-top">
                <td className="py-1.5 pr-3">
                  {/* A logical id is matched against an API response — mono. */}
                  <span className="font-mono">{resource.resourceLogicalId}</span>
                  {requires.length > 0 && (
                    <span className="text-text-secondary block text-xs">
                      {t('templates:DETAIL.REQUIRES')}{' '}
                      <span className="font-mono">{requires.join(', ')}</span>
                    </span>
                  )}
                </td>
                <td className="py-1.5 pr-3">
                  <Chip size="sm" variant="primary">
                    {resource.kind}
                  </Chip>
                </td>
                <td className="py-1.5 pr-3">
                  {resource.declaredVersionRange ? (
                    <span className="font-mono">{resource.declaredVersionRange}</span>
                  ) : (
                    <EmptyCell />
                  )}
                </td>
                <td className="py-1.5">
                  <span className="font-mono tabular-nums">{resource.resourceVersion}</span>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </Card>
  );
}

function VariablesCard({ release }: { release: ReleaseDetail }) {
  const { t } = useI18n('templates');
  const variables = release.variables ?? [];

  return (
    <Card
      title={t('templates:DETAIL.VARIABLES')}
      hint={t('templates:DETAIL.VARIABLE_COUNT', { amount: variables.length })}
    >
      {variables.length === 0 ? (
        <p className="text-text-secondary text-sm">{t('templates:DETAIL.NO_VARIABLES')}</p>
      ) : (
        <ul className="space-y-3">
          {variables.map((variable) => (
            <li key={variable.name} className={`${surfaceClasses('raised')} p-3`}>
              <div className="flex flex-wrap items-center gap-2">
                {/* A variable name is a user-authored key — mono, never transformed. */}
                <span className="text-text font-mono text-[12.5px] font-medium">
                  {variable.name}
                </span>
                {variable.type && (
                  <Chip size="sm" variant="soft" className="font-mono">
                    {variable.type}
                  </Chip>
                )}
                <Chip size="sm" variant={variable.required ? 'warning' : 'soft'}>
                  {t(variable.required ? 'templates:DETAIL.REQUIRED' : 'templates:DETAIL.OPTIONAL')}
                </Chip>
              </div>
              {variable.description && (
                <p className="text-text-secondary mt-1 text-xs">{variable.description}</p>
              )}
              {variable.default !== undefined && variable.default !== null && (
                <p className="text-text-secondary mt-1 text-xs">
                  {t('templates:DETAIL.DEFAULT')}{' '}
                  <span className="font-mono">{String(variable.default)}</span>
                </p>
              )}
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

function BindingsCard({ release }: { release: ReleaseDetail }) {
  const { t } = useI18n('templates');
  const requirements = release.nodeRequirements ?? [];
  const providers = release.requiredIntegrations ?? [];

  return (
    <Card title={t('templates:DETAIL.BINDINGS')}>
      {providers.length > 0 && (
        <div className="mb-3 flex flex-wrap items-center gap-1.5">
          {providers.map((provider) => (
            <Chip key={provider} size="sm" variant="default">
              {provider}
            </Chip>
          ))}
        </div>
      )}
      {requirements.length === 0 ? (
        <p className="text-text-secondary text-sm">{t('templates:DETAIL.NO_BINDINGS')}</p>
      ) : (
        <ul className="space-y-3">
          {requirements.map((requirement) => (
            <li key={requirement.logicalNodeRef} className={`${surfaceClasses('raised')} p-3`}>
              {/* The node ref is the identity — it wraps rather than truncating. */}
              <p className="text-text font-mono text-[12.5px] break-all">
                {requirement.logicalNodeRef}
              </p>
              <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
                <Chip size="sm" variant="soft" className="font-mono">
                  {requirement.nodeType}
                </Chip>
                {requirement.versionRange && (
                  <Chip size="sm" variant="soft" className="font-mono">
                    {requirement.versionRange}
                  </Chip>
                )}
              </div>
              {(requirement.integrationBindings ?? []).map((binding) => (
                <p key={binding.ref} className="text-text-secondary mt-1.5 text-xs">
                  <span className="font-mono">{binding.ref}</span>
                  {' · '}
                  {binding.provider}
                  {binding.requiredScopes && binding.requiredScopes.length > 0 && (
                    <>
                      {' · '}
                      <span className="font-mono">{binding.requiredScopes.join(' ')}</span>
                    </>
                  )}
                </p>
              ))}
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

export type { EntryDetail };
