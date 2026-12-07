/**
 * The Schema Builder hand-off offer (a coordinated change).
 *
 * Shown once, right after a new entity type is published: *your type exists, give it a
 * page*. It lives in `entity-view-builder` rather than in `schema-builder` because every
 * fact it needs is this feature's — the `entity-views:create` grant, whether the type
 * already has a view, and where the wizard lives — and a copy of that knowledge on the other
 * side of the app is a copy that goes stale. Schema Builder imports one component and passes
 * two callbacks.
 *
 * ## Declining is final for this session, and that is the AC
 *
 * "Declining leaves the type on its resolved default with no nagging." So: no re-offer, no
 * badge, no reminder anywhere. The caller remembers the decline; this component renders
 * nothing once closed. A type without its own view is not a defect — the resolution ladder gives
 * every type a page — so there is nothing to nag about.
 *
 * ## Navigation is the caller's
 *
 * `onCreateView` / `onEditView` are passed in, matching the route-owns-navigation rule the
 * sibling surfaces follow. This component decides WHAT to offer; it never decides where the
 * author lands.
 */

import { useI18n } from '@/i18n';
import { Button, Dialog, Spinner } from '@/shared/components/ui/primitives';
import { useEntityViewPermissions } from '@/authorization/hooks';
import { useViewRecord } from '../api/drafts';
import { isNotFound } from '../api/wizard';
import { handoffActionLabelKey, handoffOffer, type HandoffAction } from '../model/handoff';

export interface ViewHandoffOfferProps {
  /** The entity type that was just published — its SLUG, which is the view's key. */
  entityTypeId: string;
  /** Its display name, for the copy. Falls back to the id. */
  displayName?: string;
  isOpen: boolean;
  /** Declined, dismissed, or handed off — the caller stops offering either way. */
  onClose: () => void;
  /** Start the wizard for this type, with `via Schema Builder` provenance. */
  onCreateView: (entityTypeId: string) => void;
  /** Open the editor on the view this type already has. */
  onEditView: (entityTypeId: string) => void;
}

export function ViewHandoffOffer(props: ViewHandoffOfferProps) {
  /*
    A CLOSED offer runs no hooks at all.

    Schema Builder mounts this component unconditionally and lets `isOpen` decide, so on every
    single render of the schema toolbar — every keystroke in the field editor — a body that ran
    its hooks up front would consult the feature-flag service and the permission context for an
    offer nobody asked for. It also made react-query a hard dependency of the toolbar: the
    SchemaBuilderPage integration suite, which renders the toolbar with no QueryClientProvider
    because the toolbar needs none, died with "No QueryClient set" from a dialog that was not
    even open.

    Hooks cannot be called conditionally, so the gate is a component boundary rather than an
    `if` — closed means unmounted, and unmounted asks nothing.
  */
  if (!props.isOpen) return null;
  return <OpenViewHandoffOffer {...props} />;
}

function OpenViewHandoffOffer({
  entityTypeId,
  displayName,
  onClose,
  onCreateView,
  onEditView,
}: ViewHandoffOfferProps) {
  const { t } = useI18n(['entities', 'common']);
  const { canCreate, canRead } = useEntityViewPermissions();

  // The read is only started when the author could act on the offer AND they hold the
  // capability the read needs. `GET /entity-views/*` is gated on `entity-views:read` at the
  // edge, which is a DIFFERENT capability from `create` — asking anyway produced a guaranteed
  // 403 on every hand-off for a create-only author, while the docstring claimed no request was
  // made on behalf of someone who could not act.
  const eligible = canCreate;
  const record = useViewRecord(eligible && canRead ? entityTypeId : '');

  if (!eligible) return null;

  // `record.data` is `undefined` while loading AND after a refused read. The offer's
  // `unknown` branch is for the second case, so the spinner has to cover the first —
  // otherwise a slow read renders "we could not check" and then corrects itself.
  if (canRead && record.isLoading) {
    return (
      <Dialog isOpen onClose={onClose} size="sm" aria-label={t('common:ACCESSIBILITY.LOADING')}>
        <div className="flex justify-center py-8" data-testid="view-handoff-loading">
          <Spinner size="md" label={t('common:ACCESSIBILITY.LOADING')} />
        </div>
      </Dialog>
    );
  }

  /*
    A 404 is the ANSWER, not a failure: `GET /entity-views/{id}` raises ENTITYVIEW-006 when the
    type has neither a draft nor an active view — which is exactly a freshly published type,
    this story's primary path. Mapping it to an empty record is what makes the create branch
    reachable at all; without it every hand-off told a fully-granted author "we could not check
    whether this type already has a page", and the read had in fact answered.
  */
  const record404 = isNotFound(record.error);
  const known = record404 ? {} : record.data;
  const offer = handoffOffer(canRead ? known : undefined, { canCreate });
  if (offer === null) return null;

  const label = displayName ?? entityTypeId;

  const run = (action: HandoffAction) => {
    if (action === 'create-view' || action === 'start-new-draft') onCreateView(entityTypeId);
    if (action === 'edit-existing') onEditView(entityTypeId);
    onClose();
  };

  return (
    <Dialog isOpen onClose={onClose} size="sm" aria-label={t(`entities:${offer.titleKey}`)}>
      <div data-testid="view-handoff-offer" data-kind={offer.kind}>
        <h2 className="text-base font-semibold text-[var(--color-text)]">
          {t(`entities:${offer.titleKey}`, { type: label })}
        </h2>
        <p className="mt-1 text-sm text-[var(--color-text-secondary)]">
          {t(`entities:${offer.bodyKey}`, { type: label })}
        </p>
        <div className="mt-4 flex flex-wrap gap-2">
          {offer.actions.map((action, index) => (
            <Button
              key={action}
              size="sm"
              /* Primary / SECONDARY / ghost, in that order. The first action is primary —
                 on a type that already has a view that is edit-existing, not start-new-draft,
                 because publishing a fresh wizard draft over a live page is the destructive
                 choice and it does not get the default. `decline` is the quietest: rendering
                 it identically to start-new-draft left the AC's "secondary" with no
                 treatment of its own. */
              variant={index === 0 ? 'primary' : action === 'decline' ? 'ghost' : 'secondary'}
              onPress={() => run(action)}
              data-testid={`view-handoff-${action}`}
            >
              {t(`entities:${handoffActionLabelKey(action)}`)}
            </Button>
          ))}
        </div>
      </div>
    </Dialog>
  );
}
