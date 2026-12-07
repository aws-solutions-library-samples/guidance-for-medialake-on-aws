/**
 * ArtCredit — the visible credit a licensed image obliges us to show.
 *
 * ## Why this is a component and not a tooltip somebody adds later
 *
 * A CC BY image may be used only if the creator, the licence and the source are
 * credited where a viewer can reach them, and if modifications are indicated. We
 * always crop, so the modification note is never optional. That makes the credit
 * part of the feature, not decoration on top of it.
 *
 * ## Why an affordance rather than always-on text
 *
 * Creative Commons requires attribution "in any reasonable manner based on the
 * medium". A credit line printed under every card in a grid of two hundred is
 * unreadable, which serves nobody; a reachable, keyboard-accessible affordance on
 * the image plus a tenant-wide credits page is the reasonable form for this medium.
 * That is a judgement call, and it is recorded here rather than left implicit.
 *
 * ## What it can rely on
 *
 * The API refuses to STORE art whose licence requires credit unless the creator,
 * licence code, licence URL and source page are all present. So this never has to
 * render half a credit — if `attributionRequired` is set, the fields are there.
 * Unattributed art (a user's own upload, or a CC0/public-domain image) renders
 * nothing at all.
 */

import { Info } from 'lucide-react';
import { Button, Popover } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';

/** The attribution block as every art record carries it. */
export interface ArtAttribution {
  creatorName?: string;
  creatorUrl?: string;
  creditLine?: string;
  licenseCode?: string;
  licenseUrl?: string;
  sourcePageUrl?: string;
  attributionRequired?: boolean;
  modifications?: string[];
  /**
   * Provenance, written by the person-portrait pipeline and absent on a human
   * upload. Not part of the visible credit — it records which source the image
   * came from, who it depicts, and when and how its rights were checked, so an
   * accepted file can be explained and revalidated later.
   */
  provider?: string;
  providerAssetId?: string;
  subjectId?: string;
  rightsCheckedAt?: string;
  rightsVerification?: string;
  rightsStatement?: string;
}

export interface ArtCreditProps {
  attribution?: ArtAttribution | null;
  /** Extra classes for positioning inside an image frame. */
  className?: string;
}

/**
 * Whether a credit needs to be shown at all.
 *
 * Exported because callers need it to decide whether to reserve space in an image
 * frame — asking this component to render and having it return `null` would leave
 * a layout that shifts once art is attributed.
 */
export function hasDisplayableCredit(attribution?: ArtAttribution | null): boolean {
  if (!attribution) return false;
  // A creator name is the minimum that makes a credit meaningful. `creditLine`
  // alone also qualifies: some sources supply a pre-composed string and nothing
  // else, and rendering that verbatim is exactly what they ask for.
  return Boolean(attribution.creatorName || attribution.creditLine);
}

export function ArtCredit({ attribution, className }: ArtCreditProps) {
  const { t } = useI18n('media');
  if (!hasDisplayableCredit(attribution)) return null;
  const credit = attribution as ArtAttribution;

  return (
    <Popover
      aria-label={t('ART.CREDIT_TITLE')}
      trigger={
        <Button
          variant="unstyled"
          aria-label={t('ART.CREDIT_TITLE')}
          className={
            className ??
            // `text-white` rather than a semantic token: this sits on the
            // overlay-backdrop tint over arbitrary artwork, so the contrast pair is
            // the backdrop and not any theme surface. `text-white` is what the
            // codebase's other on-image glyphs use for the same reason.
            'absolute bottom-1 right-1 rounded-full bg-overlay-backdrop p-1 text-white'
          }
          data-testid="art-credit-trigger"
        >
          <Info aria-hidden="true" className="size-3.5" />
        </Button>
      }
    >
      <div className="max-w-xs space-y-1 p-3 text-xs text-text" data-testid="art-credit-popover">
        <p className="font-medium">{t('ART.CREDIT_TITLE')}</p>

        {credit.creditLine ? (
          // A pre-composed credit line is used VERBATIM when the source supplied
          // one — recomposing it from parts would misstate what they asked for.
          <p data-testid="art-credit-line">{credit.creditLine}</p>
        ) : (
          <p data-testid="art-credit-creator">
            {credit.creatorUrl ? (
              <a
                href={credit.creatorUrl}
                target="_blank"
                rel="noopener noreferrer nofollow"
                className="underline"
              >
                {t('ART.CREDIT', { creator: credit.creatorName })}
              </a>
            ) : (
              t('ART.CREDIT', { creator: credit.creatorName })
            )}
          </p>
        )}

        {credit.licenseCode && (
          <p data-testid="art-credit-license">
            {credit.licenseUrl ? (
              <a
                href={credit.licenseUrl}
                target="_blank"
                rel="noopener noreferrer nofollow"
                className="underline"
              >
                {credit.licenseCode}
              </a>
            ) : (
              credit.licenseCode
            )}
          </p>
        )}

        {credit.sourcePageUrl && (
          <p>
            <a
              href={credit.sourcePageUrl}
              target="_blank"
              rel="noopener noreferrer nofollow"
              className="underline"
              data-testid="art-credit-source"
            >
              {t('ART.CREDIT_SOURCE')}
            </a>
          </p>
        )}

        {/* CC BY 4.0 requires indicating that changes were made, and framing an
              image for a slot always changes it. Shown whenever the write recorded
              a modification rather than being inferred, so a future uncropped
              source does not claim one. */}
        {(credit.modifications ?? []).length > 0 && (
          <p className="text-text-secondary" data-testid="art-credit-modified">
            {t('ART.CREDIT_MODIFIED')}
          </p>
        )}
      </div>
    </Popover>
  );
}
