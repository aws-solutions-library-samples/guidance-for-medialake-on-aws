/**
 * Search Profile management.
 *
 * The screen's job is to make the publish gate legible. A profile only serves
 * queries when its bound fields verify against the projection's field bindings,
 * so the states that matter are not "saved / unsaved" but:
 *
 *   published            every binding resolved
 *   published_degraded   an OPTIONAL binding was unavailable — runs with the
 *                        valid subset, and we say which parts were dropped
 *   blocked              a REQUIRED binding was unavailable — not selectable
 *
 * Surfacing that distinction is the whole point: a facet that silently renders
 * against nothing is the failure this feature exists to remove, so a degraded
 * profile must never look identical to a healthy one.
 *
 * LAYOUT NOTE — every action used to be a same-weight secondary button in a
 * seven-high ladder down the right edge, which buried Publish among Delete and
 * made the card read as a toolbar with a title. The row now leads with the two
 * actions an operator repeats (Publish, Coverage) and files the rest under an
 * overflow menu, so the profile's STATE is the loudest thing on the card.
 */

import { useState } from 'react';
import { AlertTriangle, ChevronDown, MoreHorizontal } from 'lucide-react';

import { RequirePermission } from '@/authorization';
import { useI18n } from '@/i18n';
import {
  Badge,
  Button,
  Dialog,
  Menu,
  MenuSeparator,
  Select,
  SelectItem,
  Spinner,
  Surface,
} from '@/shared/components/ui/primitives';
import { formatDateTime } from '@/shared/utils/format';
import { logger } from '@/utils/logger';

import {
  useArchiveSearchProfile,
  useDefaultProfile,
  useDeleteSearchProfile,
  useProfileDependencies,
  usePublishSearchProfile,
  useSearchProfiles,
  useSetDefaultProfile,
  useValidateSearchProfile,
} from '../api';
import { ProfileEditorDialog } from './ProfileEditorDialog';
import { keywordBindingsOf } from '../model';
import type { Degradation, ProfileStatus, SearchMode, SearchProfile } from '../types';

/** Status → badge intent. Degraded is deliberately NOT success-coloured. */
const STATUS_VARIANT: Record<ProfileStatus, 'success' | 'warning' | 'danger' | 'default'> = {
  published: 'success',
  published_degraded: 'warning',
  blocked: 'danger',
  draft: 'default',
  validating: 'default',
  archived: 'default',
};

/**
 * The retrieval mode is a stored enum, so it needs its own label.
 *
 * Interpolating the raw value printed `keyword` mid-sentence in every locale —
 * an untranslated string leaking into UI copy.
 */
const MODE_LABEL_KEY: Record<SearchMode, string> = {
  keyword: 'SEARCH_PROFILES.EDITOR.MODE_KEYWORD',
  hybrid: 'SEARCH_PROFILES.EDITOR.MODE_HYBRID',
  embedding: 'SEARCH_PROFILES.EDITOR.MODE_EMBEDDING',
};

/** One `label / value` pair in a card's metadata strip. */
function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex min-w-[7rem] flex-col">
      <dt className="text-[0.6875rem] uppercase tracking-wide text-text-secondary">{label}</dt>
      <dd className="text-sm font-medium text-text">{value}</dd>
    </div>
  );
}

function DegradationList({ items, blocking }: { items: Degradation[]; blocking: boolean }) {
  const { t } = useI18n('settings');
  if (items.length === 0) return null;
  return (
    // A callout, not a grey list: these are the reasons part of the profile will
    // not run, and they were previously styled the same as the "3 facets" line.
    // Blocked reads DANGER, degraded reads warning — the same distinction the
    // status badge carries, for the same reason: a profile that serves nothing
    // must not look like one that serves most things.
    <div
      className={
        blocking
          ? 'mt-3 rounded-lg border border-status-error-text/25 bg-status-error-bg/50 px-3 py-2'
          : 'mt-3 rounded-lg border border-status-warning-text/25 bg-status-warning-bg/50 px-3 py-2'
      }
      data-testid="profile-degradations"
    >
      <p
        className={
          blocking
            ? 'flex items-center gap-1.5 text-xs font-medium text-status-error-text'
            : 'flex items-center gap-1.5 text-xs font-medium text-status-warning-text'
        }
      >
        <AlertTriangle aria-hidden="true" className="h-3.5 w-3.5 shrink-0" />
        {t('SEARCH_PROFILES.DEGRADATIONS_TITLE', { n: items.length })}
      </p>
      <ul className="mt-1.5 space-y-1">
        {items.map((d, index) => (
          <li key={`${d.kind}-${d.fieldId ?? index}`} className="text-sm text-text-secondary">
            {/* Always name the field and the reason — an unnamed omission is
                indistinguishable from a working control that happens to be empty. */}
            <span className="font-medium text-text">{d.fieldId ?? d.feature ?? d.kind}</span>
            {': '}
            {d.detail || d.reason}
          </li>
        ))}
      </ul>
    </div>
  );
}

function CoverageReport({ profileId }: { profileId: string }) {
  const { t } = useI18n('settings');
  const { data, isLoading } = useProfileDependencies(profileId);

  if (isLoading) return <Spinner aria-label={t('SEARCH_PROFILES.LOADING_COVERAGE')} />;
  if (!data) return null;

  return (
    <div
      className="mt-3 rounded-lg border border-[var(--surface-border)]"
      data-testid="profile-coverage"
    >
      <p className="border-b border-[var(--surface-border)] px-3 py-2 text-xs text-text-secondary">
        {t('SEARCH_PROFILES.COVERAGE_SUMMARY', {
          // Every projection the gate resolved against, with its revision. Naming one
          // would report whichever sorted first for a failure in a different lane.
          projections: data.projections.map((p) => `${p.projectionId} r${p.revision}`).join(', '),
          unbound: String(data.unboundCount),
        })}
      </p>
      {/* Bounded and scrollable: the activated catalog runs to dozens of fields,
          and an unbounded list pushed every other profile off the screen. */}
      <ul className="max-h-64 divide-y divide-[var(--surface-border)] overflow-y-auto">
        {data.fields.map((field) => (
          <li
            key={`${field.feature}-${field.fieldId}`}
            className="grid grid-cols-[6rem_1fr_auto] items-center gap-3 px-3 py-1.5 text-sm"
          >
            <Badge variant={field.bound ? 'success' : 'danger'}>{field.feature}</Badge>
            {/* Friendly name leads; the raw id is secondary context. */}
            <span className="truncate text-text">{field.displayName}</span>
            {/* The physical target is shown because "which field did this
                actually resolve to?" is the question an operator has when a
                facet looks wrong. Monospaced because it is an index field name,
                not prose. */}
            <span
              className={
                field.bound
                  ? 'font-mono text-xs text-text-secondary'
                  : 'text-xs text-status-error-text'
              }
            >
              {field.bound ? field.physicalField : t('SEARCH_PROFILES.UNBOUND')}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

function ProfileRow({ profile, isDefault }: { profile: SearchProfile; isDefault: boolean }) {
  const { t } = useI18n('settings');
  const [expanded, setExpanded] = useState(false);
  const [editing, setEditing] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [lastValidation, setLastValidation] = useState<ProfileStatus | null>(null);

  const validate = useValidateSearchProfile();
  const publish = usePublishSearchProfile();
  const setDefault = useSetDefaultProfile();
  const archive = useArchiveSearchProfile();
  const remove = useDeleteSearchProfile();

  const executable = profile.status === 'published' || profile.status === 'published_degraded';

  const runValidate = async () => {
    try {
      const result = await validate.mutateAsync({ id: profile.profileId });
      setLastValidation(result.wouldPublishAs);
    } catch (error) {
      logger.error('Profile validation failed', { error });
    }
  };

  const onMenuAction = async (key: string | number) => {
    switch (key) {
      case 'validate':
        await runValidate();
        return;
      case 'edit':
        setEditing(true);
        return;
      case 'default':
        try {
          await setDefault.mutateAsync({ profileId: profile.profileId });
        } catch (error) {
          logger.error('Setting the default profile failed', { error });
        }
        return;
      case 'archive':
        try {
          await archive.mutateAsync({ id: profile.profileId });
        } catch (error) {
          logger.error('Archiving the profile failed', { error });
        }
        return;
      case 'delete':
        setConfirmDelete(true);
        return;
      default:
        return;
    }
  };

  return (
    <Surface className="p-4" hover data-testid={`profile-row-${profile.profileId}`}>
      <div className="flex items-start justify-between gap-4">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="truncate text-base font-semibold text-text">{profile.display.name}</h3>
            <Badge variant={STATUS_VARIANT[profile.status]} data-testid="profile-status">
              {t(`SEARCH_PROFILES.STATUS.${profile.status.toUpperCase()}`)}
            </Badge>
            {isDefault ? (
              <Badge variant="primary" data-testid="profile-default-badge">
                {t('SEARCH_PROFILES.TENANT_DEFAULT')}
              </Badge>
            ) : null}
          </div>
          {profile.display.description ? (
            <p className="mt-1 text-sm text-text-secondary">{profile.display.description}</p>
          ) : null}

          {/* The four numbers that describe the profile's shape, as labelled
              pairs. As one interpolated sentence they read as prose and could
              not be scanned across cards. */}
          <dl className="mt-3 flex flex-wrap gap-x-6 gap-y-2" data-testid="profile-summary">
            <Stat
              label={t('SEARCH_PROFILES.EDITOR.SEARCH_MODE')}
              value={t(
                MODE_LABEL_KEY[profile.retrievalPolicy.searchMode] ?? MODE_LABEL_KEY.keyword
              )}
            />
            <Stat
              label={t('SEARCH_PROFILES.STAT_FIELDS')}
              value={String(keywordBindingsOf(profile).length)}
            />
            <Stat
              label={t('SEARCH_PROFILES.STAT_FACETS')}
              value={String(profile.facets?.length ?? 0)}
            />
            <Stat
              label={t('SEARCH_PROFILES.STAT_SORTS')}
              value={String(profile.sorts?.length ?? 0)}
            />
            {/* Locale- and timezone-aware via the shared formatter; the API returns
                ISO-8601 UTC and never a pre-formatted string. */}
            <div data-testid="profile-updated-at">
              <Stat
                label={t('SEARCH_PROFILES.STAT_UPDATED')}
                value={formatDateTime(profile.updatedAt)}
              />
            </div>
          </dl>

          <DegradationList
            items={profile.degradations ?? []}
            blocking={profile.status === 'blocked'}
          />
          {lastValidation ? (
            <p className="mt-2 text-sm text-text" data-testid="validation-result">
              {t('SEARCH_PROFILES.WOULD_PUBLISH_AS', {
                status: t(`SEARCH_PROFILES.STATUS.${lastValidation.toUpperCase()}`),
              })}
            </p>
          ) : null}
          {expanded ? <CoverageReport profileId={profile.profileId} /> : null}
        </div>

        {/* Two repeated actions, then everything else behind "⋯". */}
        <div className="flex shrink-0 items-center gap-2">
          <Button
            size="sm"
            variant="primary"
            isDisabled={publish.isPending}
            onPress={async () => {
              try {
                await publish.mutateAsync({ id: profile.profileId });
              } catch (error) {
                logger.error('Profile publish failed', { error });
              }
            }}
            data-testid="profile-publish"
          >
            {t('SEARCH_PROFILES.PUBLISH')}
          </Button>
          <Button
            size="sm"
            variant="secondary"
            onPress={() => setExpanded((value) => !value)}
            data-testid="profile-coverage-toggle"
          >
            {t('SEARCH_PROFILES.COVERAGE')}
            <ChevronDown
              aria-hidden="true"
              className={`ml-1 h-3.5 w-3.5 transition-transform ${expanded ? 'rotate-180' : ''}`}
            />
          </Button>
          <Menu onAction={onMenuAction}>
            <Button
              variant="ghost"
              size="sm"
              className="h-8 px-1.5"
              aria-label={t('SEARCH_PROFILES.MORE_ACTIONS')}
              data-testid="profile-actions"
            >
              <MoreHorizontal aria-hidden="true" className="h-4 w-4" />
            </Button>
            <Menu.Popover>
              <Menu.Menu aria-label={t('SEARCH_PROFILES.MORE_ACTIONS')}>
                <Menu.Item id="validate">{t('SEARCH_PROFILES.VALIDATE')}</Menu.Item>
                <Menu.Item id="edit">{t('SEARCH_PROFILES.EDIT')}</Menu.Item>
                {/* Only an executable profile may become the default — a draft or
                    blocked default would resolve to a profile that cannot serve. */}
                {executable && !isDefault ? (
                  <Menu.Item id="default">{t('SEARCH_PROFILES.MAKE_DEFAULT')}</Menu.Item>
                ) : null}
                <MenuSeparator />
                {profile.status !== 'archived' && !isDefault ? (
                  <Menu.Item id="archive">{t('SEARCH_PROFILES.ARCHIVE')}</Menu.Item>
                ) : null}
                {/* The tenant default cannot be deleted out from under users — the
                    backend rejects it too, but omitting the action explains why
                    instead of erroring. */}
                {!isDefault ? (
                  <Menu.Item id="delete" variant="danger">
                    {t('SEARCH_PROFILES.DELETE')}
                  </Menu.Item>
                ) : null}
              </Menu.Menu>
            </Menu.Popover>
          </Menu>
        </div>
      </div>

      {editing ? (
        <ProfileEditorDialog isOpen={editing} onClose={() => setEditing(false)} profile={profile} />
      ) : null}

      {/* Destructive, so it confirms in a dialog. Inline confirmation grew the
          action column and pushed the card's own content around. */}
      <Dialog
        isOpen={confirmDelete}
        onClose={() => setConfirmDelete(false)}
        size="sm"
        aria-label={t('SEARCH_PROFILES.DELETE')}
      >
        <div className="space-y-4 p-2" data-testid="profile-delete-confirm">
          <h3 className="text-lg font-semibold text-text">{t('SEARCH_PROFILES.DELETE')}</h3>
          <p className="text-sm text-text-secondary">
            {t('SEARCH_PROFILES.DELETE_CONFIRM_NAMED', { name: profile.display.name })}
          </p>
          <div className="flex justify-end gap-2">
            <Button
              variant="secondary"
              onPress={() => setConfirmDelete(false)}
              data-testid="profile-delete-cancel"
            >
              {t('SEARCH_PROFILES.EDITOR.CANCEL')}
            </Button>
            <Button
              variant="danger"
              isDisabled={remove.isPending}
              onPress={async () => {
                try {
                  await remove.mutateAsync(profile.profileId);
                } catch (error) {
                  logger.error('Deleting the profile failed', { error });
                } finally {
                  setConfirmDelete(false);
                }
              }}
              data-testid="profile-delete-confirm-btn"
            >
              {t('SEARCH_PROFILES.DELETE')}
            </Button>
          </div>
        </div>
      </Dialog>
    </Surface>
  );
}

export function SearchProfilesPanel() {
  const { t } = useI18n('settings');
  const { data: profiles, isLoading, error } = useSearchProfiles();
  const { data: defaultProfile } = useDefaultProfile();
  const [creating, setCreating] = useState(false);
  const [statusFilter, setStatusFilter] = useState<'all' | ProfileStatus>('all');
  const [sortDir, setSortDir] = useState<'asc' | 'desc'>('asc');

  if (isLoading) {
    return <Spinner aria-label={t('SEARCH_PROFILES.LOADING')} />;
  }

  if (error) {
    return (
      <Surface className="p-4" data-testid="profiles-error">
        <p className="text-danger">{t('SEARCH_PROFILES.LOAD_ERROR')}</p>
      </Surface>
    );
  }

  const all = profiles ?? [];

  const items = all
    .filter((p) => statusFilter === 'all' || p.status === statusFilter)
    .sort((a, b) => {
      const compared = a.display.name.localeCompare(b.display.name);
      return sortDir === 'asc' ? compared : -compared;
    });

  return (
    <RequirePermission action="configure" subject="Tenant">
      <div className="space-y-5">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="max-w-2xl" data-onboarding="search-profiles-header">
            <h1 className="text-2xl font-semibold text-text">{t('SEARCH_PROFILES.TITLE')}</h1>
            <p className="mt-1 text-sm text-text-secondary">{t('SEARCH_PROFILES.SUBTITLE')}</p>
          </div>
          <Button variant="primary" onPress={() => setCreating(true)} data-testid="profile-create">
            {t('SEARCH_PROFILES.CREATE')}
          </Button>
        </div>

        {/* The controls sit on their own surface so they read as a toolbar rather
            than as the first card in the list. */}
        <Surface className="flex flex-wrap items-end justify-between gap-3 p-3">
          <div className="flex flex-wrap items-end gap-3">
            <Select
              label={t('SEARCH_PROFILES.FILTER_STATUS')}
              items={[
                { id: 'all', name: t('SEARCH_PROFILES.STATUS_ALL') },
                { id: 'published', name: t('SEARCH_PROFILES.STATUS.PUBLISHED') },
                { id: 'published_degraded', name: t('SEARCH_PROFILES.STATUS.PUBLISHED_DEGRADED') },
                { id: 'blocked', name: t('SEARCH_PROFILES.STATUS.BLOCKED') },
                { id: 'draft', name: t('SEARCH_PROFILES.STATUS.DRAFT') },
                // `validating` is a real lifecycle state the card already renders, and
                // the key exists in both locales — omitting it here made a profile
                // mid-validation unreachable from the filter.
                { id: 'validating', name: t('SEARCH_PROFILES.STATUS.VALIDATING') },
                { id: 'archived', name: t('SEARCH_PROFILES.STATUS.ARCHIVED') },
              ]}
              selectedKey={statusFilter}
              onSelectionChange={(key) => setStatusFilter(key as 'all' | ProfileStatus)}
              data-testid="profile-status-filter"
            >
              {/* `SelectItem`, not a bare span: RAC builds the ListBox collection from
                  these children, so a plain element yields an EMPTY collection — the
                  trigger renders blank and the popover has nothing to pick. */}
              {(item) => <SelectItem id={item.id}>{item.name}</SelectItem>}
            </Select>
            {/* Sorting both directions, per the review checklist. */}
            <Button
              variant="secondary"
              size="sm"
              onPress={() => setSortDir((d) => (d === 'asc' ? 'desc' : 'asc'))}
              data-testid="profile-sort-toggle"
            >
              {sortDir === 'asc'
                ? t('SEARCH_PROFILES.SORT_NAME_ASC')
                : t('SEARCH_PROFILES.SORT_NAME_DESC')}
            </Button>
          </div>
          {/* Says when a filter is hiding profiles — a filtered list that looks
              like the whole list is how "my profile disappeared" happens. */}
          <p className="text-xs text-text-secondary" data-testid="profile-count">
            {t('SEARCH_PROFILES.COUNT', { shown: items.length, total: all.length })}
          </p>
        </Surface>

        {items.length === 0 ? (
          <Surface className="p-8 text-center" data-testid="profiles-empty">
            <p className="text-text">{t('SEARCH_PROFILES.EMPTY_TITLE')}</p>
            <p className="mx-auto mt-1 max-w-md text-sm text-text-secondary">
              {t('SEARCH_PROFILES.EMPTY_DESC')}
            </p>
          </Surface>
        ) : (
          <div className="space-y-3" data-testid="profiles-list">
            {items.map((profile) => (
              <ProfileRow
                key={profile.profileId}
                profile={profile}
                // The list response already carries the authoritative flag, resolved
                // from the tenant default POINTER server-side. Relying only on the
                // separate default-profile query meant that while it was pending,
                // stale or failed, the tenant default rendered with no badge and
                // offered archive and delete. The backend refuses the delete, so the
                // data was safe — the UI flow was not.
                isDefault={
                  profile.isTenantDefault || profile.profileId === defaultProfile?.profileId
                }
              />
            ))}
          </div>
        )}

        {creating ? (
          <ProfileEditorDialog isOpen={creating} onClose={() => setCreating(false)} />
        ) : null}
      </div>
    </RequirePermission>
  );
}
