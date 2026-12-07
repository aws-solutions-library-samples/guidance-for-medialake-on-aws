/**
 * "Rebuild from the current schema", and the comparison that makes it a decision.
 *
 * Four states, and they are four different answers rather than four renderings of one:
 *
 * 1. **rebuildable, nothing pending** — one button, and the copy says what it will and will not
 *    do (a candidate; the draft is untouched);
 * 2. **a candidate is waiting** — the diff against the current draft, then Accept / Discard;
 * 3. **a candidate that is IDENTICAL** — said out loud, with Accept withheld. "The schema moved
 *    and your page does not need to" is a useful answer, and offering an accept that changes
 *    nothing would waste the author's decision;
 * 4. **not rebuildable** — the reason, and for a template-sourced view a pointer at re-adopt
 *    rather than a refusal, because that is the door that works.
 *
 * ## The offer is withheld, not refused
 *
 * `rebuildRefusalKey` mirrors the server's ENTITYVIEW-042 reasons so the button is absent where
 * the write path would refuse it (the A4-5 rule: an offer is a claim about the write path). The
 * server still re-checks — this surface reads a row it does not own — but an author should not
 * learn about a state by pressing a button and reading a 409.
 *
 * ## Accept sends the DRAFT's revision
 *
 * The candidate has none: it is generated, read, then accepted or discarded, never edited. The row
 * at risk is the draft this overwrites, and a candidate generated before an editor save must not
 * silently discard the save — so the accept is occ-protected on the draft the author last read.
 */

import { useI18n } from '@/i18n';
import { Button, Chip, Spinner, toast } from '@/shared/components/ui/primitives';
import { useEntityViewPermissions } from '@/authorization/hooks';
import {
  useAcceptRebuild,
  useCreateRebuild,
  useDiscardRebuild,
  useRebuildCandidate,
} from '../api/rebuild';
import { firstServerFinding } from '../api/wizard';
import { rebuildRefusalKey } from '../model/generationProvenance';
import {
  diffChangeGlyph,
  diffChangeLabelKey,
  diffChangeVariant,
  diffKindLabelKey,
} from '../model/viewsList';

export interface RebuildSectionProps {
  entityTypeId: string;
  /**
   * Why the SERVER says a rebuild is unavailable, or absent when it is available.
   *
   * Not the provenance: this surface used to re-derive the decision from it and got it wrong in
   * both directions, because the overview's provenance fold and the rebuild route's row selection
   * are deliberately different. The server makes the decision once and this renders it.
   */
  rebuildRefusal?: string | null;
  /** The draft's revision, when there is a draft. Sent with the accept as its occ token. */
  draftRevision?: number | null;
}

export function RebuildSection({
  entityTypeId,
  rebuildRefusal,
  draftRevision,
}: RebuildSectionProps) {
  const { t } = useI18n(['entities', 'common']);
  const { canCreate, canUpdate } = useEntityViewPermissions();
  const refusal = rebuildRefusalKey(rebuildRefusal);
  // All four routes require `entity-views:create`. Gated at the READ too, not only at the
  // buttons: a principal without it gets a 403 from the GET, and an error state on a section
  // they may not use at all is worse than the section not being there.
  //
  // Also gated on the server's REFUSAL. When `rebuildRefusal` is set no candidate can exist —
  // the create route answers ENTITYVIEW-042 — so the read is a guaranteed 404 on every panel
  // open, and its only possible result is the `null` the refused branch ignores. Reading the
  // server's own answer instead of asking a question it has already refused.
  const candidate = useRebuildCandidate(entityTypeId, {
    enabled: canCreate && refusal === null,
  });
  const create = useCreateRebuild();
  const accept = useAcceptRebuild();
  const discard = useDiscardRebuild();

  const pending = candidate.data ?? null;

  // An author who cannot UPDATE a draft cannot accept a rebuild over one, and the server refuses
  // it. Offering the rebuild anyway would produce a candidate they can only discard.
  const blockedByPermission = draftRevision != null && !canUpdate;

  const handleRebuild = () => {
    create.mutate(entityTypeId, {
      onError: (error) => {
        const finding = firstServerFinding(error);
        toast.error(
          finding
            ? t('entities:VIEW_BUILDER.REBUILD.FAILED_WITH', { finding })
            : t('entities:VIEW_BUILDER.REBUILD.FAILED')
        );
      },
    });
  };

  const handleAccept = () => {
    accept.mutate(
      { entityTypeId, revision: draftRevision ?? null },
      {
        onSuccess: () => toast.success(t('entities:VIEW_BUILDER.REBUILD.ACCEPTED')),
        onError: (error) => {
          // The occ conflict is the one an author can act on: their draft moved since the
          // candidate was built, and re-reading is the remedy. A generic failure would hide it.
          const finding = firstServerFinding(error);
          toast.error(
            finding
              ? t('entities:VIEW_BUILDER.REBUILD.ACCEPT_REFUSED', { finding })
              : t('entities:VIEW_BUILDER.REBUILD.ACCEPT_FAILED')
          );
        },
      }
    );
  };

  const handleDiscard = () => {
    discard.mutate(entityTypeId, {
      onSuccess: () => toast.success(t('entities:VIEW_BUILDER.REBUILD.DISCARDED')),
      onError: () => toast.error(t('entities:VIEW_BUILDER.REBUILD.DISCARD_FAILED')),
    });
  };

  // The whole section is withheld without `create`. Not disabled-with-reason: the author cannot
  // act on it and there is nothing here for them to read (A4-5 — an offer is a claim about the
  // write path, and so is a panel).
  if (!canCreate) return null;

  // `!refusal` makes the invariant structural rather than a consequence of react-query's
  // `isLoading` being false while a query is disabled: a refused section has no read to wait on
  // and must never show a spinner, whatever the query layer reports.
  if (!refusal && candidate.isLoading) {
    return (
      <div className="flex justify-center py-4" data-testid="view-rebuild-loading">
        <Spinner size="sm" label={t('common:ACCESSIBILITY.LOADING')} />
      </div>
    );
  }

  return (
    <div data-testid="view-rebuild">
      <h4 className="text-[10px] font-bold uppercase tracking-[0.09em] text-[var(--color-text-secondary)]">
        {t('entities:VIEW_BUILDER.REBUILD.TITLE')}
      </h4>

      {refusal ? (
        <p
          className="mt-1 text-xs text-[var(--color-text-secondary)]"
          data-testid="view-rebuild-refused"
        >
          {t(`entities:${refusal}`)}
        </p>
      ) : pending === null ? (
        <>
          <p className="mt-1 text-xs text-[var(--color-text-secondary)]">
            {t('entities:VIEW_BUILDER.REBUILD.BODY')}
          </p>
          {blockedByPermission ? (
            <p
              className="mt-1 text-xs text-[var(--status-warning-text)]"
              data-testid="view-rebuild-forbidden"
            >
              {t('entities:VIEW_BUILDER.REBUILD.NEEDS_UPDATE')}
            </p>
          ) : (
            <Button
              size="sm"
              variant="ghost"
              className="mt-2"
              isDisabled={create.isPending}
              onPress={handleRebuild}
              data-testid="view-rebuild-start"
            >
              {t('entities:VIEW_BUILDER.REBUILD.ACTION')}
            </Button>
          )}
        </>
      ) : (
        <div className="mt-1" data-testid="view-rebuild-pending">
          <p className="text-xs text-[var(--color-text-secondary)]">
            {t(
              pending.comparedAgainst === 'active'
                ? 'entities:VIEW_BUILDER.REBUILD.COMPARED_ACTIVE'
                : 'entities:VIEW_BUILDER.REBUILD.COMPARED_DRAFT'
            )}
          </p>

          {pending.identical ? (
            // Withheld deliberately: an accept that changes nothing spends the author's decision
            // for no outcome, and the sentence is the whole answer.
            <p
              className="mt-2 text-xs text-[var(--color-text)]"
              data-testid="view-rebuild-identical"
            >
              {t('entities:VIEW_BUILDER.REBUILD.IDENTICAL')}
            </p>
          ) : pending.diff ? (
            <ul className="mt-2 space-y-1" data-testid="view-rebuild-diff">
              {pending.diff.entries.map((entry) => (
                <li
                  key={`${entry.change}-${entry.kind}-${entry.path}`}
                  className="flex items-start gap-2 text-xs"
                >
                  {/* Decoration. The accessible name below carries the change and the kind IN
                      WORDS — a glyph announces as punctuation. */}
                  <span aria-hidden="true" className="font-mono text-[var(--color-text-secondary)]">
                    {diffChangeGlyph(entry.change)}
                  </span>
                  <Chip size="sm" variant={diffChangeVariant(entry.change)}>
                    {`${t(`entities:${diffChangeLabelKey(entry.change)}`)} · ${t(
                      `entities:${diffKindLabelKey(entry.kind)}`
                    )}`}
                  </Chip>
                  <span className="min-w-0 flex-1 truncate text-[var(--color-text-secondary)]">
                    {entry.path}
                  </span>
                </li>
              ))}
            </ul>
          ) : (
            // A candidate whose comparand has since been deleted. It is still acceptable — the
            // author can take it — but there is nothing to compare it against, and reporting an
            // empty diff here would say "identical to a document that does not exist".
            <p
              className="mt-2 text-xs text-[var(--status-warning-text)]"
              data-testid="view-rebuild-no-comparand"
            >
              {t('entities:VIEW_BUILDER.REBUILD.NO_COMPARAND')}
            </p>
          )}

          <div className="mt-2 flex flex-wrap gap-2">
            {pending.identical ? null : (
              <Button
                size="sm"
                isDisabled={accept.isPending || blockedByPermission}
                onPress={handleAccept}
                data-testid="view-rebuild-accept"
              >
                {t('entities:VIEW_BUILDER.REBUILD.ACCEPT')}
              </Button>
            )}
            <Button
              size="sm"
              variant="ghost"
              isDisabled={discard.isPending}
              onPress={handleDiscard}
              data-testid="view-rebuild-discard"
            >
              {t('entities:VIEW_BUILDER.REBUILD.DISCARD')}
            </Button>
          </div>
          {blockedByPermission && !pending.identical ? (
            <p className="mt-1 text-xs text-[var(--status-warning-text)]">
              {t('entities:VIEW_BUILDER.REBUILD.NEEDS_UPDATE')}
            </p>
          ) : null}
        </div>
      )}
    </div>
  );
}
