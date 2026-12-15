/**
 * The persona-identity GOVERNANCE panels: an identity's stored faces, and the evidence
 * bindings that identify it.
 *
 * ## Why these are not sections
 *
 * Both sit outside the component catalog on purpose. A catalog member is something a view
 * author places into a group — and can therefore leave out, reorder, or hide. These two
 * are the record of what identifies a person and what biometrics are held for them, so a
 * view definition must not be able to remove them, for the same reason the erasure walk
 * does not consult one. They are placed by this module and by nothing else.
 *
 * ## Why it is one module rather than two call sites
 *
 * This defect class has now happened twice, identically: a panel was mounted only on
 * `LegacyEntityDetail`, which the reader route renders only as the ladder's floor — so
 * every entity type WITH a designed view lost it silently. `EvidenceSection` was found by
 * live E2E; `FaceProfileSection` was missed by that sweep and found by the next one, and
 * its absence is why a tenant's custom face index was invisible on the person page that
 * exists to show it (the home-index badge lives in that panel).
 *
 * Both arrangements now mount this one component, so the third instance of that bug would
 * have to delete a call site rather than merely forget one: `rail` had the panels and
 * `stacked` did not, which made a person view authored as stacked — or built from the
 * `custom` archetype, which is stacked — the next place for them to go missing.
 *
 * ## The person gate
 *
 * Both panels read per-entity, so gating on the type is what keeps every other type's page
 * at its previous page-open cost. It is the entity's OWN type, from whichever of the two
 * id-only reads has answered; on a type-unknown first paint nothing mounts, and the page
 * re-renders with the panels once the type resolves — the same second wave the evidence
 * panel already had.
 *
 * The gate is `person`, or any entity that IS an identity (`identityKind` is set on it).
 * The type catalog cannot say whether a type is an identity type, but the entity can say
 * whether it is one, and that is the question these panels answer. It was `person` alone
 * while the generic screen still mounted them for every type; with that screen retired,
 * a tenant whose cast members are a custom type would otherwise have lost the record of
 * the faces held for them. An entity of another type that is not an identity (an
 * organization, a topic) mounts nothing, where the generic screen drew four empty panels.
 */

import { AppearancesSection } from '../components/AppearancesSection';
import { EvidenceSection } from '../components/EvidenceSection';
import { FaceProfileSection } from '../components/FaceProfileSection';
import { VoiceSection } from '../components/VoiceSection';
import type { ContextSummary } from '../api';
import type { Entity } from '../types';

export interface IdentityGovernancePanelsProps {
  entityId: string;
  entity?: Entity;
  summary?: ContextSummary;
}

/**
 * The panels for an identity, or nothing at all for any other type.
 *
 * Ordered appearances, then faces, then evidence — the legacy detail page's order and its
 * reasoning: the rollup answers what somebody opening a person asks first ("where is this
 * person?"), the face profile is the governance record beneath it, and generic evidence
 * bindings (a celebrity id, a voice vector address) are the same record for the
 * non-face modalities.
 *
 * Each panel decides its own emptiness, and they do not decide it the same way. The
 * evidence panel renders nothing for an identity holding no bindings. The faces panel
 * renders nothing only when the deployment can neither hold nor store a vector. The
 * appearances panel renders its own empty state whenever the rollup route ANSWERS — it
 * returns `null` only when the route is absent altogether — so on a deployment that has
 * the route it is a visible "appears nowhere yet" row rather than nothing. That is the
 * honest reading of an identity with no folded contributions, and it is deliberately not
 * suppressed here: a panel that hid itself would make an empty contribution ledger
 * indistinguishable from a working one.
 */
export function IdentityGovernancePanels({
  entityId,
  entity,
  summary,
}: IdentityGovernancePanelsProps) {
  const entityType = entity?.entityTypeId || summary?.entityType;
  if (entityType !== 'person' && entity?.identityKind === undefined) return null;

  return (
    <>
      <AppearancesSection entityId={entityId} />
      {/*
        Person-faces T3.6: the two biometric records side by side on a wide page (stacked
        on a narrow one), so what is held for a person's face and voice reads as one set.
        Each still decides its own emptiness; the person gate above is unchanged.
        "Wide" is the panels' own width, not the window's: the rail arrangement mounts them
        in a 300px column on a wide window, where a viewport breakpoint squeezed both into
        that column side by side and the voice panel covered the face panel. `grid-cols-1`
        (minmax(0, 1fr)) keeps one column at the panel's width, so long text truncates
        instead of widening the column past the rail.
      */}
      <div className="@container">
        <div
          className="grid grid-cols-1 gap-4 @min-[640px]:grid-cols-2"
          data-testid="identity-biometrics"
        >
          <FaceProfileSection entityId={entityId} />
          <VoiceSection entityId={entityId} />
        </div>
      </div>
      <EvidenceSection entityId={entityId} />
    </>
  );
}
