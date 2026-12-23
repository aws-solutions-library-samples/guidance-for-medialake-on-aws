/**
 * LegacyEntityDetail — the floor for an entity the page renderer cannot draw at all.
 *
 * ## Where it still renders
 *
 * Two cases, both in `EntityViewRoute`: the entity's type cannot be learned (both
 * id-only reads failed, or the entity carries no type), and resolution found no designed
 * view while the entity read itself produced no entity. It owns the not-found and
 * load-failed states for those.
 *
 * It is NO LONGER what a type with no designed page opens on. That is the default page:
 * a definition generated from what the entity holds (`view-renderer/defaultView.ts`) and
 * drawn by the same shell as every designed page. The rest of this comment describes the
 * screen as it was built for that earlier job.
 *
 * The name is historical. This began as a VERBATIM extraction of the pre-renderer
 * screen with two callers: the route when the `entityViews` tenant
 * flag was OFF, and the renderer when resolution returned the fallback sentinel.
 *
 * The flag is gone (see `routes/_layout/metadata/entities.$entityId.tsx`), so the
 * second caller is the only one left — resolution's fallback sentinel, rung 3 of
 * the resolution ladder — and this file has exactly one job: render an
 * entity of a type that has **no designed page** as well as it can be rendered
 * from core data alone — name, type, counts, aliases, external ids, metadata
 * namespaces and relationships.
 *
 * It is no longer the verbatim move it was extracted as: the presentation was
 * redesigned for that one job (see below), so treat the pre-renderer screen as
 * ancestry rather than as a contract this file still honours.
 *
 * The presentation was redesigned for that job rather than left as the 2-column
 * field grid it inherited: an identity band, a stated reason for the generic
 * layout, a compact fact strip, then the same sections as before. Every colour is
 * a semantic token (`--surface-bg`, `--surface-border`, `--surface-elevated-bg`,
 * `text-text*`) because raw hex is a lint error outside the token-authoring files,
 * and because a fallback that ignored the active theme would look broken in the
 * one place the product is admitting it has nothing designed.
 *
 * `Field`, `initialsOf` and `cardClass` stay local to this file. The relationship
 * region and the related-assets row are their own modules: both grew past what a
 * local helper should hold (a grid, a card family, a cursor-complete read).
 *
 * ## Who owns what on this screen
 *
 * Two lines of work meet here, and they divide by concern rather than by file:
 *
 * - **The layout and how the page is organised** belongs to the entity-pages
 *   work: what regions exist, their order, and which region a given fact belongs
 *   in. The band states what the thing IS, the fact strip carries counts and
 *   provenance, the sections carry content, and the "no designed page" notice sits
 *   at the foot.
 * - **Identity itself** — the persona model, its vocabulary, its badge colours and
 *   the surfaces that read face data (`IdentityBadges`, `AppearancesSection`,
 *   `FaceProfileSection`, `identity-labels.ts`) — belongs to the persona-identity
 *   work. This screen mounts those components and does not second-guess what they
 *   say.
 *
 * So identity content arriving here is placed by the rules above rather than
 * appended: the badges joined the band's type/status row instead of sitting beside
 * a second `h1`, and they are not restated as fields in the strip. `status`
 * (`active` / `inactive` / `deprecated`) and `lifecycleState` (`draft` / `active` /
 * `merged` / `archived`) are different vocabularies, so the band shows both.
 *
 * ## Why this page is CENTRED while the designed pages are full-bleed
 *
 * `AppLayout`'s `<main>` sets padding and no width policy at all, so every route
 * is full-bleed and each one rolls its own cap — 29 files carry an ad-hoc
 * `max-w-*`. The designed entity pages opt out of a cap on purpose (`ViewComposition`
 * documents dropping the old 1024px shell, and `arrangements.test.tsx` pins its
 * absence) because a resolved definition has enough content to fill a wide monitor,
 * and its sections size themselves off CONTAINER queries rather than the viewport.
 *
 * This page is the opposite case by definition: it exists because the type has no
 * designed page, so it renders core data alone — a band, four facts, a few sections.
 * Capped at `max-w-5xl` and left-aligned, that read as a column of content pinned to
 * the left of an empty screen. `mx-auto` is the whole fix: the cap was already here,
 * it simply had no centring.
 *
 * A width policy in `<main>` itself would be the tempting generalisation and is NOT
 * safe to add blind: the same element carries `scrollbar-gutter: stable` precisely
 * because a ~15px content-width change was enough to re-cross a react-grid-layout
 * breakpoint and oscillate the dashboard. Anything that changes content width
 * app-wide has to be evaluated against that class of bug, page by page.
 */

import { getEntityTrashRetentionDays } from '@/config/awsConfig';
import { Link, useNavigate } from '@/shared/components/navigation/spaceLinks';
import { clsx } from 'clsx';
import { useMemo, useState } from 'react';
import { ChevronRight, History, Pencil, Trash2 } from 'lucide-react';
import { Button, toast } from '@/shared/components/ui/primitives';
import { confirm } from '@/shared/components/feedback';
import { usePermission } from '@/authorization';
import { useI18n } from '@/i18n';
import {
  useEntity,
  useDeleteEntity,
  useDeleteRelationship,
  useRelationshipTypes,
  useSetPrimaryAsset,
} from '../api';
import { CreateEntityDialog } from './CreateEntityDialog';
import { LinkRelationshipDialog } from './LinkRelationshipDialog';
import { EntityMetadataSection } from './EntityMetadataSection';
import { RelatedAssetsSection } from './RelatedAssetsSection';
import { EntityGraphPanel } from './EntityGraphPanel';
import { RelationshipsRegion } from './RelationshipsRegion';
import { useAllEntityRelationships } from '../api/relationshipPages';
import { IdentityBadges } from './IdentityBadges';
import { AppearancesSection } from './AppearancesSection';
import { EvidenceSection } from './EvidenceSection';
import { VoiceSection } from './VoiceSection';
import { FaceProfileSection } from './FaceProfileSection';
import {
  formatMetadataValue,
  isNamespacePayload,
  relationshipCounterpart,
  relationshipTypeLabel,
} from './entity-metadata-model';
import { trashConfirmOptions } from '../model/trashConfirm';
import { useTrashedToast } from './useTrashedToast';
import { EntityWebSources } from '../view-renderer/EntityWebSources';
import { WEB_SOURCE_METADATA_KEYS } from '../view-renderer/webSources';

const cardClass = clsx(
  'surface-backdrop surface-noise border rounded-xl p-3',
  'bg-[var(--surface-bg)] border-[var(--surface-border)]'
);

function Field({ label, value }: { label: string; value: string }) {
  return (
    <div className={cardClass}>
      <dt className="text-xs uppercase tracking-wide text-text-secondary">{label}</dt>
      <dd className="text-text mt-1">{value}</dd>
    </div>
  );
}

/**
 * Up to two initials for the identity monogram.
 *
 * Takes the first character of the first and last whitespace-separated words, so
 * "Ana Moreira" reads `AM` and a single-word name reads one letter rather than a
 * padded pair. Falls back to `?` on an empty or whitespace-only name: the header
 * still needs a shape, and an empty circle looks like a failed image load.
 */
function initialsOf(name: string): string {
  const words = name.trim().split(/\s+/).filter(Boolean);
  if (words.length === 0) return '?';
  const first = words[0]?.[0] ?? '';
  const last = words.length > 1 ? (words[words.length - 1]?.[0] ?? '') : '';
  return (first + last).toUpperCase() || '?';
}

function RelationshipsSection({
  entityId,
  canLink,
  onLink,
}: {
  entityId: string;
  canLink: boolean;
  onLink: () => void;
}) {
  const { t } = useI18n(['entities', 'common']);
  // Cursor-COMPLETE: the region offers sorting and filtering, and sorting a
  // silently-truncated set is worse than not sorting. See `relationshipPages.ts`.
  const { rows: relationships, isLoading, truncated } = useAllEntityRelationships(entityId);
  const { data: relationshipTypes = [] } = useRelationshipTypes();
  const deleteRelationship = useDeleteRelationship(entityId);
  // Primary asset (drives the entity's card thumbnail / key-art fallback).
  // Reads the same detail cache the page already populated; the override is
  // gated on the entity update capability, matching the view renderer's gate.
  const { data: entity } = useEntity(entityId);
  const { can } = usePermission();
  const canSetPrimary = can('update', 'Entity');
  const setPrimary = useSetPrimaryAsset(entityId);

  // One catalog read labels every row (React Query dedupes, 5 min stale).
  const typesById = useMemo(
    () => new Map(relationshipTypes.map((type) => [type.id, type])),
    [relationshipTypes]
  );

  const handleUnlink = async (relationshipId: string) => {
    const confirmed = await confirm({
      title: t('RELATIONSHIPS.UNLINK_TITLE'),
      message: t('RELATIONSHIPS.UNLINK_CONFIRM'),
      tone: 'danger',
      confirmLabel: t('RELATIONSHIPS.REMOVE'),
    });
    if (!confirmed) return;
    deleteRelationship.mutate(relationshipId, {
      onSuccess: () => toast.success(t('RELATIONSHIPS.UNLINK_SUCCESS')),
      onError: () => toast.error(t('RELATIONSHIPS.UNLINK_ERROR')),
    });
  };

  /*
    Asset edges become the media row; the list keeps the entity edges, so no edge
    is rendered twice and nothing that was reachable stops being reachable — the
    unlink control travels with its edge onto the card.

    The heading split is CONDITIONAL on there being assets. An entity whose graph
    is made only of other entities keeps the single "Relationships" heading it has
    always had, rather than growing a "Related Entities" heading with nothing to
    contrast against.
  */
  const assetRelationships = useMemo(
    () =>
      relationships
        .filter((r) => relationshipCounterpart(r).kind === 'asset')
        .map((r) => ({
          relationshipId: r.relationshipId,
          assetId: relationshipCounterpart(r).id,
          label: relationshipTypeLabel(r.relationshipType, typesById.get(r.relationshipType)),
          metadata: r.metadata,
          // An incoming edge is owned by the other end, exactly as for the rows.
          canUnlink: canLink && r.direction !== 'incoming',
        })),
    [relationships, typesById, canLink]
  );
  const entityRelationships = useMemo(
    () => relationships.filter((r) => relationshipCounterpart(r).kind !== 'asset'),
    [relationships]
  );

  return (
    <>
      <RelatedAssetsSection
        relationships={assetRelationships}
        isUnlinkPending={deleteRelationship.isPending}
        onUnlink={(relationshipId) => void handleUnlink(relationshipId)}
        primaryAssetId={entity?.primaryAssetId ?? null}
        canSetPrimary={canSetPrimary}
        isSetPrimaryPending={setPrimary.isPending}
        onSetPrimary={(assetId) =>
          setPrimary.mutate(
            { assetId },
            {
              onSuccess: () => toast.success(t('PRIMARY_ASSET.SET_SUCCESS')),
              onError: () => toast.error(t('PRIMARY_ASSET.SET_ERROR')),
            }
          )
        }
      />

      <RelationshipsRegion
        relationships={entityRelationships}
        typesById={typesById}
        canLink={canLink}
        isLoading={isLoading}
        truncated={truncated}
        hasAssetRow={assetRelationships.length > 0}
        isUnlinkPending={deleteRelationship.isPending}
        onUnlink={(relationshipId) => void handleUnlink(relationshipId)}
        onLink={onLink}
      />

      {/*
        The graph goes UNDER the relationships, because it answers the next question
        rather than the same one: the region above lists what this entity touches, and
        the panel shows what those things touch in turn. Shown on load — the read is kept
        small by opening at two hops, not by hiding the answer behind a press.
      */}
      <EntityGraphPanel entityId={entityId} />
    </>
  );
}

export function LegacyEntityDetail({
  entityId,
  onOpenActivity,
}: {
  entityId: string;
  /**
   * Opens the Provenance & activity panel, which the route owns and mounts beside
   * this page. Absent, the control is not drawn: a button that opened nothing would
   * be worse than none.
   */
  onOpenActivity?: () => void;
}) {
  const navigate = useNavigate();
  const { t } = useI18n(['entities', 'common']);
  const { can } = usePermission();
  const canUpdate = can('update', 'Entity');
  const canDelete = can('delete', 'Entity');
  const canLink = can('link', 'Entity');
  const { data: entity, isLoading, isError } = useEntity(entityId);
  const deleteEntity = useDeleteEntity();
  const showTrashed = useTrashedToast();
  const [isEditOpen, setIsEditOpen] = useState(false);
  const [isLinkOpen, setIsLinkOpen] = useState(false);

  const handleDelete = async () => {
    const confirmed = await confirm(
      trashConfirmOptions(t, entity?.name, getEntityTrashRetentionDays())
    );
    if (!confirmed) return;

    deleteEntity.mutate(entityId, {
      onSuccess: () => {
        showTrashed({ id: entityId, name: entity?.name });
        navigate({ to: '/metadata/entities' });
      },
      onError: () => toast.error(t('DELETE.ERROR')),
    });
  };

  if (isLoading) {
    return <div className="p-6 text-text-secondary">{t('LOADING')}</div>;
  }

  if (isError || !entity) {
    return (
      <div className="space-y-4 p-6">
        <Link to="/metadata/entities" className="text-sm text-primary hover:underline">
          {t('DETAIL.BACK_TO_ENTITIES')}
        </Link>
        <div className="space-y-1">
          <h1 className="text-2xl font-bold text-text">{t('DETAIL.NOT_FOUND')}</h1>
          <p className="text-text-secondary">{t('DETAIL.NOT_FOUND_DESC')}</p>
        </div>
      </div>
    );
  }

  // Namespace metadata (a nested payload keyed by namespace) is rendered by
  // EntityMetadataSection; anything scalar left on the map is loose V1 metadata
  // (e.g. set directly on create) and keeps its simple key/value list. The web
  // verification keys are left out: the Sources section below the fact strip
  // shows them, and `webSources` would otherwise print as a JSON string.
  const webSourceKeys: readonly string[] = WEB_SOURCE_METADATA_KEYS;
  const looseMetadataEntries = Object.entries(entity.metadata ?? {}).filter(
    ([key, value]) => !isNamespacePayload(value) && !webSourceKeys.includes(key)
  );
  const externalIdEntries = Object.entries(entity.externalIds ?? {});

  return (
    /*
      `data-testid` stays `entity-detail-legacy` deliberately.

      It is the Generic Fallback View's identity handle, and eleven renderer tests
      plus the M1 E2E path assert a POSITIVE on it — "the renderer is absent" is not
      the same claim, because an error boundary, a failed resolve and a crashed route
      are all absent too. Renaming the handle would buy a tidier name and cost every
      one of those assertions, so the presentation below was redesigned in place and
      the handle left alone.
    */
    <div className="mx-auto w-full max-w-5xl space-y-5 p-2" data-testid="entity-detail-legacy">
      {/*
        Trail rather than a lone "back" link. The designed pages open on a
        breadcrumb, and the fallback had only a back link — so the one page that
        cannot say where it sits in a hierarchy also failed to say where it sits in
        the app. `EntityBreadcrumb` is not reusable here: it resolves ancestry from
        the resolved view, which is exactly what a fallback does not have. So this
        is the flat trail the type can actually support — Entities / Type / this
        entity — following the same nav/ol/chevron/aria-current pattern.
      */}
      <nav aria-label={t('DETAIL.BREADCRUMB')} className="min-w-0">
        <ol className="flex flex-wrap items-center gap-1.5 text-sm">
          <li>
            <Link to="/metadata/entities" className="text-primary hover:underline">
              {t('TITLE')}
            </Link>
          </li>
          <li aria-hidden="true" className="text-text-secondary">
            <ChevronRight className="h-3.5 w-3.5" />
          </li>
          <li className="text-text-secondary">{entity.entityTypeId}</li>
          <li aria-hidden="true" className="text-text-secondary">
            <ChevronRight className="h-3.5 w-3.5" />
          </li>
          <li aria-current="page" className="min-w-0 truncate font-medium text-text">
            {entity.name}
          </li>
        </ol>
      </nav>

      {/*
        Identity band. The designed pages open on a header that states what this
        thing IS before it lists anything about it, and the fallback had no
        equivalent — it opened on a bare `h1` and went straight into a field grid.
        Initials rather than key art: a type with no designed page has no declared
        key-art field to read, so there is nothing to show and a broken image frame
        would be worse than a monogram.
      */}
      <header
        className={clsx(
          'surface-backdrop surface-noise flex flex-wrap items-start gap-4 rounded-xl border p-5',
          'border-[var(--surface-border)] bg-[var(--surface-bg)]'
        )}
      >
        <span
          aria-hidden="true"
          className={clsx(
            'flex h-14 w-14 shrink-0 items-center justify-center rounded-full',
            'bg-[var(--surface-elevated-bg)] text-lg font-semibold text-text-secondary'
          )}
        >
          {initialsOf(entity.name)}
        </span>

        <div className="min-w-0 flex-1 space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <span className="rounded-full bg-[var(--surface-elevated-bg)] px-2 py-0.5 text-xs font-medium uppercase tracking-wide text-text-secondary">
              {entity.entityTypeId}
            </span>
            {entity.status ? (
              <span className="text-xs uppercase tracking-wide text-text-secondary">
                {entity.status}
              </span>
            ) : null}
            {/*
              The identity badges join the type/status line rather than sitting beside
              the `h1` as they do on the designed pages: this row IS the "what is this
              thing" line in the band, and the badges are three more answers to that
              question. They render nothing when the entity carries no identity fields,
              so a deployment that does no face analysis sees the band unchanged.
            */}
            <IdentityBadges
              identityKind={entity.identityKind}
              verificationState={entity.verificationState}
              lifecycleState={entity.lifecycleState}
              showLifecycle
            />
          </div>

          <h1 className="truncate text-3xl font-bold text-text" title={entity.name}>
            {entity.name}
          </h1>

          {entity.aliases && entity.aliases.length > 0 ? (
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-xs uppercase tracking-wide text-text-secondary">
                {t('DETAIL.ALSO_KNOWN_AS')}
              </span>
              {entity.aliases.map((alias) => (
                <span
                  key={alias}
                  className="rounded-md bg-[var(--surface-elevated-bg)] px-1.5 py-0.5 text-xs text-text-secondary"
                >
                  {alias}
                </span>
              ))}
            </div>
          ) : null}
        </div>

        {(onOpenActivity || canUpdate || canDelete) && (
          <div className="flex flex-wrap items-center gap-2">
            {/*
              The same control, label and test id as the designed pages' header
              (`HeaderActions`), so who made an entity is one press away on every
              entity page, and closing the panel can hand focus back to it
              (`restorePanelFocus` looks this id up). It is not gated on a write
              permission: reading provenance needs only the entity.
            */}
            {onOpenActivity && (
              <Button
                variant="ghost"
                onPress={() => onOpenActivity()}
                data-testid="header-action-activity"
              >
                <History className="w-4 h-4" />
                {t('VIEW_RENDERER.PROVENANCE_AND_ACTIVITY')}
              </Button>
            )}
            {canUpdate && (
              <Button variant="ghost" onPress={() => setIsEditOpen(true)}>
                <Pencil className="w-4 h-4" />
                {t('common:ACTIONS.EDIT')}
              </Button>
            )}
            {canDelete && (
              <Button variant="ghost" onPress={handleDelete} isDisabled={deleteEntity.isPending}>
                <Trash2 className="w-4 h-4 text-danger" />
                {t('common:ACTIONS.DELETE')}
              </Button>
            )}
          </div>
        )}
      </header>

      {/*
        The fact strip is COUNTS AND PROVENANCE — how much is attached, where it
        came from, how sure we are. Identity facts belong to the band above, which
        is why type and status moved out of this grid in the first place; the
        identity kind and verification state followed them, rather than being
        stated a second time two elements below their own badges.
      */}
      <dl className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <Field label={t('DETAIL.ASSET_COUNT')} value={String(entity.assetCount)} />
        <Field label={t('DETAIL.RELATIONSHIP_COUNT')} value={String(entity.relationshipCount)} />
        {entity.origin ? <Field label={t('DETAIL.ORIGIN')} value={entity.origin} /> : null}
        {entity.confidence != null ? (
          <Field label={t('DETAIL.CONFIDENCE')} value={String(entity.confidence)} />
        ) : null}
      </dl>

      <EntityWebSources
        metadata={entity.metadata}
        entityId={entityId}
        data-testid="entity-detail-web-sources"
      />

      {externalIdEntries.length > 0 ? (
        <section className="space-y-1">
          <h2 className="text-sm font-semibold text-text">{t('DETAIL.EXTERNAL_IDS')}</h2>
          <ul className="space-y-0.5 text-text-secondary">
            {externalIdEntries.map(([key, value]) => (
              <li key={key}>{`${key}: ${value}`}</li>
            ))}
          </ul>
        </section>
      ) : null}

      {/*
        Identity surfaces sit above the generic metadata, and in this order deliberately:
        the appearances rollup is what somebody opening a person asks first ("where is
        this person?"), and the face profile is the governance record beneath it. Both
        render nothing at all in a deployment that does not do face analysis, so the page
        is unchanged for everyone else.
      */}
      <AppearancesSection entityId={entityId} />
      <FaceProfileSection entityId={entityId} />
      {/* Stored voiceprints, shown only while the tenant keeps them. */}
      <VoiceSection entityId={entityId} />
      {/*
        Below the face profile, same rationale: generic evidence bindings (a celebrity
        id, a voice vector address) are the governance record for non-face modalities,
        and the panel renders nothing at all for an identity that holds none.
      */}
      <EvidenceSection entityId={entityId} />

      <EntityMetadataSection entityId={entityId} metadata={entity.metadata} />

      {looseMetadataEntries.length > 0 ? (
        <section className="space-y-1">
          <h2 className="text-sm font-semibold text-text">{t('DETAIL.OTHER_METADATA')}</h2>
          <ul className="space-y-0.5 text-text-secondary">
            {looseMetadataEntries.map(([key, value]) => (
              <li key={key}>{`${key}: ${formatMetadataValue(value)}`}</li>
            ))}
          </ul>
        </section>
      ) : null}

      <RelationshipsSection
        entityId={entityId}
        canLink={canLink}
        onLink={() => setIsLinkOpen(true)}
      />

      {/*
        The "no designed page yet" line lives at the BOTTOM, centred. It explains
        the page; it is not the point of it. At the top it was the first thing read
        on every visit and pushed the entity's own content down — an apology above
        the content. At the foot it is still found by anyone asking "why does this
        look plain?" and ignored by everyone else.
      */}
      <p
        className={clsx(
          'mx-auto max-w-2xl rounded-lg border border-dashed p-3 text-center text-sm',
          'border-[var(--surface-border)] text-text-secondary'
        )}
      >
        <span className="font-medium text-text">{t('DETAIL.GENERIC.NOTICE')}</span>{' '}
        {t('DETAIL.GENERIC.NOTICE_DESC')}
      </p>

      {isEditOpen && (
        <CreateEntityDialog isOpen onClose={() => setIsEditOpen(false)} entity={entity} />
      )}

      {isLinkOpen && (
        <LinkRelationshipDialog
          isOpen
          onClose={() => setIsLinkOpen(false)}
          sourceEntityId={entityId}
          sourceEntityTypeId={entity.entityTypeId}
          sourceIdentityKind={entity.identityKind}
        />
      )}
    </div>
  );
}
