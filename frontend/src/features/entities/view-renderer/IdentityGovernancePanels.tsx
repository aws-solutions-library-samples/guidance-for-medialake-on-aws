/**
 * The persona-identity GOVERNANCE panels: an identity's appearances, its stored faces and
 * voice, and the evidence bindings that identify it. They are the body of the Identity tab
 * of the Provenance & activity panel (`activity/EntityActivityPanel.tsx`).
 *
 * ## Why these are not sections
 *
 * They sit outside the component catalog on purpose. A catalog member is something a view
 * author places into a group, and can therefore leave out, reorder or hide. These are the
 * record of what identifies a person and what biometrics are held for them, so a view
 * definition must not be able to remove them, for the same reason the erasure walk does not
 * consult one. They are reached from the panel tab, and the page carries one entry control
 * that opens it (`IdentityPanelEntry`).
 *
 * ## Why they live in a panel and not on the page
 *
 * Pinned on the page they took a lot of room and pushed the designed content down. In the
 * panel they cost nothing until asked for: the tab's content mounts only while the tab is
 * selected, so none of their reads (appearances, faces, face collection, voice, evidence)
 * fires on page open.
 *
 * ## Who gets the tab
 *
 * `isIdentityEntity` (`identity/isIdentityEntity.ts`): `person`, or any entity with an
 * `identityKind`. The panel decides; this component renders what it is given.
 *
 * ## One column
 *
 * The panel is 360 to 960 px wide, so the panels stack in one column. Faces and voice used
 * to sit side by side on a wide page; a panel at its minimum width cannot hold two.
 */

import { AppearancesSection } from '../components/AppearancesSection';
import { EvidenceSection } from '../components/EvidenceSection';
import { FaceProfileSection } from '../components/FaceProfileSection';
import { VoiceSection } from '../components/VoiceSection';

export interface IdentityGovernancePanelsProps {
  entityId: string;
}

/**
 * Appearances, then faces, then voice, then evidence: the legacy detail page's order and
 * its reasoning. The rollup answers what somebody opening a person asks first ("where is
 * this person?"), the face and voice profiles are the governance record beneath it, and
 * generic evidence bindings (a celebrity id, a voice vector address) are the same record
 * for the non-face modalities.
 *
 * Each panel decides its own emptiness, and they do not decide it the same way. The
 * evidence panel renders nothing for an identity holding no bindings. The faces panel
 * renders nothing only when the deployment can neither hold nor store a vector. The
 * appearances panel renders its own empty state whenever the rollup route ANSWERS; it
 * returns `null` only when the route is absent altogether. That is the honest reading of an
 * identity with no folded contributions, and it is deliberately not suppressed here: a panel
 * that hid itself would make an empty contribution ledger indistinguishable from a working
 * one.
 */
export function IdentityGovernancePanels({ entityId }: IdentityGovernancePanelsProps) {
  return (
    <div className="space-y-4" data-testid="identity-biometrics">
      <AppearancesSection entityId={entityId} />
      <FaceProfileSection entityId={entityId} />
      <VoiceSection entityId={entityId} />
      <EvidenceSection entityId={entityId} />
    </div>
  );
}
