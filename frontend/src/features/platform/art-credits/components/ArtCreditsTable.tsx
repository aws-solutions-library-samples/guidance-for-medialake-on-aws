/**
 * ArtCreditsTable — every licensed image the tenant displays, and its credit.
 *
 * ## Why this page exists
 *
 * A CC BY image may be used only if the creator, the licence and the source are
 * credited somewhere a viewer can reach. A popover on each image satisfies that
 * for someone who navigates to that record and notices the affordance — which is a
 * thin guarantee for an obligation. This page is the durable half: one place that
 * lists every attributed image, so the credit is always reachable and an operator
 * can answer "what licensed material are we displaying, under what terms?" without
 * opening every record.
 *
 * It is also the audit view. Toggling off "attributed only" lists ALL stored art,
 * which is how you check provenance across the tenant rather than only the images
 * that happen to carry a licence block.
 *
 * ## Why it lives under platform, and why it makes two requests
 *
 * Presentation art has two owners — entities keep it in a sibling `ART#` row,
 * collections embed it on the collection row — and each domain owns its own table,
 * so there is no single read that returns both. This component is the composition
 * point, which is why it sits in `features/platform` rather than inside either
 * domain feature.
 *
 * The two reads are independent on purpose: one domain returning 403 or failing
 * degrades that section and still renders the other, rather than blanking a
 * compliance register. A section that could not be read says so — it is never
 * silently reported as "no credits", because that would assert compliance nobody
 * verified.
 */

import { useMemo, useState } from 'react';
import { ExternalLink } from 'lucide-react';
import { Link } from '@tanstack/react-router';
import { useI18n } from '@/i18n';
import { Button, Checkbox, Skeleton } from '@/shared/components/ui/primitives';
import { useArtCredits } from '@/features/entities/api';
import { useEntityNameMap } from '@/features/entities/api/relationshipPages';
import { useCollectionArtCredits } from '@/features/collections/api';

/** A credit row, normalized across the two owning domains. */
interface CreditRow {
  key: string;
  mediaPath: string;
  slot: string;
  ownerLabel: string;
  ownerKind: 'entity' | 'collection';
  /** Absent when the owner id is missing, which makes the row unlinkable. */
  ownerId?: string;
  createdAt?: string;
  attribution?: {
    creatorName?: string;
    creditLine?: string;
    licenseCode?: string;
    licenseUrl?: string;
    sourcePageUrl?: string;
  };
}

export function ArtCreditsTable() {
  const { t } = useI18n(['entities', 'media', 'common']);
  const [attributedOnly, setAttributedOnly] = useState(true);

  const entityCredits = useArtCredits({ attributedOnly });
  const collectionCredits = useCollectionArtCredits({ attributedOnly });

  // Entity art rows carry only an entityId — the provenance row has no name on it.
  // Without this the "Used on" column printed a raw
  // `entity-154c450b-2cd7-4120-af17-e65962eb2d53` next to a collection shown by
  // NAME, in the same table. This register is read by a person deciding whether a
  // credit is being honoured, and an opaque id tells them nothing about which
  // record is displaying the image.
  //
  // Memoized rather than inlined: `data?.items ?? []` allocates a fresh array on
  // every render, which would re-run the row fold below every time regardless of
  // whether anything changed.
  const entityRows = useMemo(() => entityCredits.data?.items ?? [], [entityCredits.data]);
  // Enabled only once there is an entity row to resolve, so the register does not
  // pay for a name list it will not use.
  const { names: entityNames } = useEntityNameMap(entityRows.length > 0);

  const rows = useMemo<CreditRow[]>(() => {
    const merged: CreditRow[] = [];

    for (const item of entityRows) {
      const resolved = item.entityId ? entityNames.get(item.entityId) : undefined;
      merged.push({
        key: `entity-${item.entityId ?? ''}-${item.slot}`,
        mediaPath: item.mediaPath,
        slot: item.slot,
        ownerKind: 'entity',
        ownerId: item.entityId,
        // Name when we have one, id only as the last resort — never a blank cell,
        // because "no owner" and "owner whose name did not resolve" are different
        // facts and the second must still be traceable.
        ownerLabel: resolved?.name || item.entityId || '—',
        createdAt: item.createdAt,
        attribution: item.attribution,
      });
    }

    for (const item of collectionCredits.data?.items ?? []) {
      merged.push({
        key: `collection-${item.collectionId}-${item.slot}`,
        mediaPath: item.mediaPath,
        slot: item.slot,
        ownerKind: 'collection',
        ownerId: item.collectionId,
        // Name where we have one: a collection id is opaque, and this register is
        // read by a person deciding whether a credit is being honoured.
        ownerLabel: item.collectionName ?? item.collectionId,
        attribution: item.attribution,
      });
    }

    // Newest first where a timestamp exists. Collection covers carry none (the
    // record rides the collection row, whose own updated_at is not the art's), so
    // they sort last rather than being interleaved on a value we would have to
    // invent.
    return merged.sort((a, b) => (b.createdAt ?? '').localeCompare(a.createdAt ?? ''));
  }, [entityRows, entityNames, collectionCredits.data]);

  const isLoading = entityCredits.isLoading || collectionCredits.isLoading;
  // Both failing is a failed read. One failing is a partial register, which is
  // reported inline so the page still discharges the half it could load.
  const allFailed = entityCredits.isError && collectionCredits.isError;
  const partial = !allFailed && (entityCredits.isError || collectionCredits.isError);
  // Distinct from `partial`: nothing failed, but a read hit its bound, so rows
  // exist that are not on this page. Both reads are bounded server-side, and a
  // register that shows a capped page as the whole set understates what the tenant
  // displays — which is the single claim this surface has to get right.
  const truncated =
    Boolean(entityCredits.data?.hasMore) || Boolean(collectionCredits.data?.hasMore);

  if (isLoading) {
    return (
      <div className="space-y-2 p-4" data-testid="art-credits-loading">
        <Skeleton className="h-8 w-full" />
        <Skeleton className="h-8 w-full" />
        <Skeleton className="h-8 w-full" />
      </div>
    );
  }

  if (allFailed) {
    return (
      <div className="flex flex-col items-start gap-2 p-4" data-testid="art-credits-error">
        <p className="text-sm text-danger">{t('ART_CREDITS.LOAD_FAILED')}</p>
        <Button
          variant="secondary"
          size="sm"
          onPress={() => {
            void entityCredits.refetch();
            void collectionCredits.refetch();
          }}
        >
          {t('common:ACTIONS.RETRY')}
        </Button>
      </div>
    );
  }

  return (
    <div className="space-y-4 p-4" data-testid="art-credits">
      <div>
        <h1 className="text-lg font-medium text-text">{t('ART_CREDITS.TITLE')}</h1>
        <p className="mt-1 max-w-2xl text-sm text-text-secondary">{t('ART_CREDITS.INTRO')}</p>
      </div>

      {partial && (
        // Named rather than generic: "part of this register could not be read" is
        // only actionable if you know which part is missing.
        <p className="text-sm text-warning" data-testid="art-credits-partial">
          {t('ART_CREDITS.PARTIAL', {
            source: entityCredits.isError
              ? t('ART_CREDITS.SOURCE_ENTITIES')
              : t('ART_CREDITS.SOURCE_COLLECTIONS'),
          })}
        </p>
      )}

      {truncated && (
        <p className="text-sm text-warning" data-testid="art-credits-truncated">
          {t('ART_CREDITS.TRUNCATED')}
        </p>
      )}

      <Checkbox
        isSelected={attributedOnly}
        onChange={setAttributedOnly}
        data-testid="art-credits-attributed-only"
      >
        {t('ART_CREDITS.ATTRIBUTED_ONLY')}
      </Checkbox>

      {rows.length === 0 ? (
        <p className="text-sm text-text-secondary" data-testid="art-credits-empty">
          {t('ART_CREDITS.EMPTY')}
        </p>
      ) : (
        /* The table scrolls INSIDE this container rather than making the whole
           `main` region scroll sideways. At 390px the register's five columns
           overflow, and without a container of its own the only way to reach
           Credit / Licence / Source was to drag the entire page horizontally —
           no scrollbar, no affordance, and those three columns are exactly the
           ones the licence obligation lives in. `overflow-x-auto` is the pattern
           the other dense tables here already use (AuditLogViewer,
           ConnectorExplorer, ServiceRoutingTab). */
        <div className="overflow-x-auto">
          <table className="w-full min-w-[46rem] text-sm" data-testid="art-credits-table">
            <caption className="sr-only">{t('ART_CREDITS.TITLE')}</caption>
            <thead>
              <tr className="border-b border-border text-left text-text-secondary">
                <th scope="col" className="py-2 pr-3 font-normal">
                  {t('ART_CREDITS.COL_IMAGE')}
                </th>
                <th scope="col" className="py-2 pr-3 font-normal">
                  {t('ART_CREDITS.COL_USED_ON')}
                </th>
                <th scope="col" className="py-2 pr-3 font-normal">
                  {t('ART_CREDITS.COL_CREATOR')}
                </th>
                <th scope="col" className="py-2 pr-3 font-normal">
                  {t('ART_CREDITS.COL_LICENSE')}
                </th>
                <th scope="col" className="py-2 font-normal">
                  {t('ART_CREDITS.COL_SOURCE')}
                </th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr
                  key={row.key}
                  className="border-b border-border/60 align-middle"
                  data-testid="art-credits-row"
                >
                  <td className="py-2 pr-3">
                    <img
                      src={row.mediaPath}
                      alt=""
                      className="h-12 w-8 rounded object-cover"
                      loading="lazy"
                    />
                  </td>
                  <td className="py-2 pr-3">
                    {/* A credit you cannot trace back to what displays it is not
                      much use, so the owner is a link, not a label. */}
                    <OwnerLink row={row} />
                    {/* The kind is parenthesised rather than only visually spaced.
                      `ml-2` separates it on screen but contributes nothing to the
                      accessible text, so a screen reader (and innerText) ran the
                      two together — "Campaign Q4collection". Found in browser
                      validation against the deployed UI. */}
                    <span className="ml-2 text-xs text-text-secondary">
                      {'('}
                      {t(
                        row.ownerKind === 'entity'
                          ? 'ART_CREDITS.OWNER_ENTITY'
                          : 'ART_CREDITS.OWNER_COLLECTION'
                      )}
                      {')'}
                    </span>
                  </td>
                  <td className="py-2 pr-3">
                    {row.attribution?.creditLine ??
                      row.attribution?.creatorName ??
                      t('ART_CREDITS.NO_CREDIT')}
                  </td>
                  <td className="py-2 pr-3">
                    {row.attribution?.licenseUrl ? (
                      <a
                        href={row.attribution.licenseUrl}
                        target="_blank"
                        rel="noopener noreferrer nofollow"
                        className="underline"
                      >
                        {row.attribution.licenseCode}
                      </a>
                    ) : (
                      (row.attribution?.licenseCode ?? '—')
                    )}
                  </td>
                  <td className="py-2">
                    {row.attribution?.sourcePageUrl ? (
                      <a
                        href={row.attribution.sourcePageUrl}
                        target="_blank"
                        rel="noopener noreferrer nofollow"
                        className="inline-flex items-center gap-1 underline"
                      >
                        {t('ART_CREDITS.COL_SOURCE')}
                        <ExternalLink aria-hidden="true" className="size-3" />
                      </a>
                    ) : (
                      '—'
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

/** The owner as a link to whatever displays the image, or a plain label. */
function OwnerLink({ row }: { row: CreditRow }) {
  if (!row.ownerId) return <>—</>;
  if (row.ownerKind === 'entity') {
    return (
      <Link
        to="/metadata/entities/$entityId"
        params={{ entityId: row.ownerId }}
        className="underline"
      >
        {row.ownerLabel}
      </Link>
    );
  }
  return (
    <Link
      to="/collections/$collectionId"
      params={{ collectionId: row.ownerId }}
      className="underline"
    >
      {row.ownerLabel}
    </Link>
  );
}
