/**
 * The preview: the author's draft, drawn as a reader would get it, on a real entity.
 *
 * ## It is the SAME composition, not a copy of it
 *
 * `ViewComposition` is the arrangement `EntityViewRoute` renders — extracted for exactly
 * this reason. A second implementation of "header above, rail beside, region inside" would
 * drift, and it would drift silently, because the entire promise of a preview is that it
 * matches. So the tree is shared and only the definition source differs: the reader's page
 * resolves the ladder, this one is handed the working draft (or the published body).
 *
 * ## The data is REAL, and that is the whole point
 *
 * No fabricated rows anywhere. The sample is one of the tenant's own entities, read through
 * the same endpoints with the author's own token, so the sections show what they will show:
 * real counts, real empty states, real partials on a sparse entity. `entityId` is a real id
 * and every section hook fires — which is the difference from the authoring canvas, where
 * `entityId: ''` holds them all closed.
 *
 * ## Access control: identical by construction, and the banner says so
 *
 * There is no `asUser` or `isPreview` parameter anywhere in this stack — server-side,
 * `resolve_view.py` and `context_summary.py` take their partition from `ctx.tenant_id`
 * exclusively and no caller input names one. So a preview cannot bypass anything: it is the
 * author's own grants, evaluated the way they always are, and `summary.actions` gates every
 * affordance fail-closed exactly as on a reader's page.
 *
 * The honest consequence, stated in the banner rather than hidden: **this is the live
 * entity.** An author typically holds `entities:update`, so a metadata section with
 * `inlineEditing: true` will offer its pencil here — and that pencil writes. Three
 * alternatives were rejected:
 *
 * - **Strip `inlineEditing` from the previewed body.** Misrepresents the definition. A
 *   reader with the grant does see the pencil, so hiding it makes the preview wrong about
 *   the thing it exists to be right about.
 * - **Fabricate a `summary` with the actions turned off.** Synthesising a per-principal
 *   permission map is precisely the access-control fiction that is forbidden, in the direction
 *   that happens to look safe.
 * - **Thread a read-only flag through the renderer.** `ViewComponentProps` is FROZEN across
 *   twelve implementers behind a registry conformance gate; a preview flag on it would be a
 *   contract change for one story, and every future component would have to remember it.
 *
 * A "preview as a reader who cannot edit" needs the server to evaluate someone else's
 * grants, which no endpoint offers. Filed, and named in the banner instead of faked.
 *
 * ## Workflow actions here are the ACTIVE view's, not the draft's (filed)
 *
 * `summary.actionSlots` is evaluated server-side against the RESOLVED view — the published
 * ACTIVE definition — because no endpoint evaluates an action set for an unpublished body.
 * So a preview of a draft that ADDS an action slot does not show it, and a preview of a
 * draft that REMOVES one still shows it.
 *
 * The fix is a server-side "evaluate this body's action set for me" seam; it does not exist
 * and is filed. Computing the set client-side from the draft is the rejected alternative for
 * the same reason the fabricated `summary` above is rejected: the set is an intersection with
 * the caller's authorization, so deriving it here is exactly the access-control fiction that is
 * forbidden — and it would be the version an author trusts.
 *
 * The LAUNCH is blocked outright rather than merely mis-scoped: pressing a previewed action
 * would start a real pipeline against the live entity. It reports through the same
 * `reportWriteSurface` sentence as the three page-level openers, because "this surface cannot
 * honour that press" is the identical statement.
 *
 * ## The write SURFACES are not opened from here
 *
 * Distinct from inline editing, and the distinction is the affordance's own honesty. A
 * page-level opener (version history, the asset picker, link relationship) is a panel this
 * surface never mounts — so pressing its CTA would do nothing at all, silently, which is
 * the dead affordance this feature has removed repeatedly. `graphLaunch.available: false`
 * is the pattern the registry already has for it: the launcher draws its strip and omits
 * its button when there is nothing behind it. The three openers report to the author rather
 * than no-op, and the graph modal IS mounted, because it is a read surface and part of what
 * a reader sees.
 */

import { useI18n } from '@/i18n';
import { clsx } from 'clsx';
import { toast } from '@/shared/components/ui/primitives';
import {
  ViewComposition,
  ViewSurfaceProvider,
  isGraphLauncherEnabledFor,
  useViewComposition,
} from '@/features/entities/view-renderer';
import type { ViewDefinitionBody } from '@/features/entities/view-renderer';
import { GraphModal } from '@/features/entities/view-renderer/graph/GraphModal';
import { useContextSummary, useEntity } from '@/features/entities/api';
import { AppScrollProvider } from '@/shared/components/layout/AppScrollContext';
import { useCallback, useEffect, useState } from 'react';
import { DEVICE_WIDTHS, type DeviceKind } from '../store';
import type { PreviewAs, SampleOption } from '../model/preview';

/** The telemetry identity a preview render reports under. */
const PREVIEW_RUNG = 'preview';

export interface PreviewSurfaceProps {
  /** The definition being previewed — the working draft, or the published body. */
  body: ViewDefinitionBody | null;
  previewAs: PreviewAs;
  /** Why there is no body, when there is none. */
  unavailable: 'no-draft' | 'never-published' | null;
  /** The published lifecycle number, when previewing `published`. */
  version: number | null;
  entityTypeId: string;
  /** The chosen sample, or `null` when the type has no entities at all. */
  sample: SampleOption | null;
  /** Whether the sample list is still loading — distinct from "there are none". */
  samplesPending: boolean;
  device: DeviceKind;
}

export function PreviewSurface({
  body,
  previewAs,
  unavailable,
  version,
  entityTypeId,
  sample,
  samplesPending,
  device,
}: PreviewSurfaceProps) {
  const { t } = useI18n('entities');
  const entityId = sample?.entity.id ?? '';
  /*
    The same two id-only reads a reader's page issues, in the same wave. Both are gated on
    a non-empty id, so the no-sample case costs nothing — which is what makes the
    zero-entity state below a structure preview rather than a failed one.
  */
  const { data: entity } = useEntity(entityId);
  const { data: summary } = useContextSummary(entityId);
  const [graphOpen, setGraphOpen] = useState(false);
  /*
    STATE, not a ref: the value is published through context, so the observers' subscribers
    have to re-run when the element arrives. A ref would hand them `null` on the mount that
    matters and never tell them otherwise.
  */
  const [scroller, setScroller] = useState<HTMLDivElement | null>(null);
  /*
    The scrollport's HEIGHT, measured — because the identity rail's ceiling has to be the box
    it lives in, and no CSS length names "the nearest scrollport".

    The rail is capped for one reason: a `sticky` box taller than its scrollport pins at its
    `top` and never unsticks, so anything below the fold inside it is unreachable. On the
    reader's page `100vh - chrome` is a fair name for that box. Here it is not — this scroller
    is nested inside a workspace and runs several hundred pixels shorter than the window, so
    the reader's expression handed the rail a ceiling TALLER than its own scrollport. Measured
    on the deployed build: a 941px cap inside a 723px box.

    Observed rather than read once: the workspace is a flex column inside `100vh` minus the
    app chrome, so this height changes when the window resizes and when the validation banner
    appears or goes.
  */
  const [scrollportHeight, setScrollportHeight] = useState<number | null>(null);
  // The first measurement is taken when the element attaches; the observer keeps it current.
  const attachScroller = useCallback((node: HTMLDivElement | null) => {
    setScroller(node);
    if (node) setScrollportHeight(node.clientHeight);
  }, []);
  useEffect(() => {
    if (scroller === null || typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(() => setScrollportHeight(scroller.clientHeight));
    observer.observe(scroller);
    return () => observer.disconnect();
  }, [scroller]);

  const composition = useViewComposition(body, {
    entityId,
    entityType: entityTypeId,
    version,
  });

  return (
    /*
      THIS element is the scrollport, and both of the renderer's observers have to know it.

      `useScrollSpy` and `useInView` root their `IntersectionObserver` at
      `useAppScrollElement()`, which on a reader's page is `AppLayout`'s `<main>`. The
      builder is inside that layout, so without a provider here they would both root at a
      container that does not scroll under this surface: the jump bar's `aria-current` would
      never move, and every deferred section would settle its in-view latch against the
      wrong box. `getScrollParent()` would have found this element — but only because the
      context is the fallback's *precondition*, and here the context is present and wrong.
    */
    <AppScrollProvider value={scroller}>
      <div
        className="flex-1 overflow-y-auto px-5 pb-8 pt-4"
        data-testid="preview-scroller"
        ref={attachScroller}
      >
        {/*
          ONE shell for both outcomes. `unavailable` decides what goes in the frame, not
          whether there is a frame: an earlier version returned a bare frame from above,
          which dropped the banner — so the author lost the "which definition / which
          entity / this is live" line at exactly the moment the surface was hardest to
          read — and dropped the scroll container with it.
        */}
        <PreviewBanner
          previewAs={previewAs}
          version={version}
          sample={sample}
          samplesPending={samplesPending}
          device={device}
        />
        <PreviewFrame device={device}>
          {unavailable !== null ? (
            <p
              className="p-8 text-center text-[12px] text-text-secondary"
              data-testid="preview-unavailable"
            >
              {t(
                unavailable === 'never-published'
                  ? 'VIEW_BUILDER.PREVIEW.NEVER_PUBLISHED'
                  : 'VIEW_BUILDER.PREVIEW.NO_DRAFT'
              )}
            </p>
          ) : (
            /*
              The openers REPORT rather than no-op: this surface mounts no version-history
              panel, no asset picker and no link dialog, so a silent handler would be a CTA
              that does nothing — and `graphLaunch.available` is the pattern the registry
              already uses to draw a launcher without a dead button. The graph IS mounted:
              it is a read surface, and part of what a reader sees.
            */
            <ViewSurfaceProvider
              openVersionHistory={reportWriteSurface}
              openAssetPicker={reportWriteSurface}
              openLinkRelationship={reportWriteSurface}
              /*
                Blocked, not wired. A launch starts a REAL pipeline against the live entity,
                which is a write in the only sense that matters — and the previewed action set
                belongs to the ACTIVE definition, not the draft on screen (see the module
                doc). Reporting is the same statement the three openers above make.
              */
              launchWorkflow={reportWriteSurface}
              openGraph={() => setGraphOpen(true)}
              graphLaunch={{
                launcherSection: isGraphLauncherEnabledFor(body),
                /*
                  `true`, exactly as the reader's page passes it, because the modal below IS
                  mounted. This is the one place the preview differs from the authoring
                  canvas, which passes `false` — there the launcher draws its strip and omits
                  its button because there is nothing to open. Looking at a graph writes
                  nothing, so the preview offers the real thing.

                  Not `graph.enabled` — that would be redundant. `launcherSection` already
                  requires `enabled`, so a strip that draws at all has an enabled graph, and
                  an `available` derived from `enabled` could never be false while visible.
                */
                available: true,
              }}
            >
              <ViewComposition
                body={body}
                drawEmptySections
                sections={composition.sections}
                arrangement={composition.arrangement}
                partition={composition.partition}
                entityId={entityId}
                entity={entity}
                summary={summary}
                telemetry={{
                  entityId,
                  entityType: entityTypeId,
                  scope: null,
                  version,
                  // A distinct rung, so a preview's section marks are never counted as a
                  // reader's. `EntityViewRoute` reports the resolution rung; nothing
                  // resolved here.
                  rung: PREVIEW_RUNG,
                }}
                /*
                  ZERO app chrome above this surface. The reader's page sits under an 80px
                  fixed band and every vertical offset in `anchors.ts` accounts for it;
                  here the scroller above is the top of the world. With the reader's
                  default the rail pinned 80px low, its `100vh - 80px` ceiling exceeded its
                  own scrollport, every jumped-to anchor landed 80px past its heading, and
                  the scrollspy held the first chip active through the first 80px.
                */
                topChromePx={0}
                /*
                  And the rail's ceiling is THIS scrollport, not the window — see
                  `scrollportHeight`. Undefined until the first measurement, which falls back
                  to the reader's expression: too tall for one frame is the same outcome the
                  surface shipped with, and a zero-height cap would collapse the rail.
                */
                railMaxHeight={scrollportHeight === null ? undefined : `${scrollportHeight}px`}
                /*
                  The fourth mitigation for "the entity is live": key art is a page-level
                  picker this surface does not mount, so the chip draws — a reader with the
                  grant sees it — and says why it cannot act here. An eligibility problem
                  the rail already found wins over this, because that is the reason a
                  reader would be shown.
                */
                changeKeyArtDisabledReason={t('VIEW_BUILDER.PREVIEW.KEY_ART_BLOCKED')}
                testId="preview-composition"
              />
              {graphOpen ? (
                <GraphModal
                  entityId={entityId}
                  isOpen
                  onClose={() => setGraphOpen(false)}
                  graph={body?.graph}
                />
              ) : null}
            </ViewSurfaceProvider>
          )}
        </PreviewFrame>
      </div>
    </AppScrollProvider>
  );

  /*
    A write CTA in a preview ANSWERS. It cannot open its panel — this surface mounts none —
    and a handler that returned silently would be the dead affordance this feature has
    removed six times, so pressing one says why and points at the page that can do it. The
    id is deliberately unused: the sentence is the same for all three, and three
    near-identical strings would be three chances to drift.
  */
  function reportWriteSurface() {
    toast(t('VIEW_BUILDER.PREVIEW.WRITE_SURFACE_BLOCKED'));
  }
}

/**
 * The recessed page frame, whose width IS the device toggle.
 *
 * The frame is also the size CONTAINER the renderer's layout breakpoints measure — see
 * `PAGE_CONTAINER_CLASS`. Before that, a 390px frame on a wide monitor still laid the
 * 300px identity rail out beside the content, so the one control whose entire job is
 * "show me the narrow layout" showed the wide one.
 */
function PreviewFrame({ device, children }: { device: DeviceKind; children: React.ReactNode }) {
  return (
    <div
      className="mx-auto rounded-[14px] border border-[var(--surface-border)] bg-[var(--surface-bg)]"
      style={{ maxWidth: DEVICE_WIDTHS[device] }}
      data-testid="preview-page-frame"
      data-device={device}
    >
      {children}
    </div>
  );
}

/**
 * The one thing a preview must say out loud.
 *
 * Three facts, in the order they matter: WHICH definition is on screen (a published preview
 * that looked like a draft preview would be the most expensive confusion this surface could
 * cause), WHICH entity, and that the entity is LIVE.
 */
function PreviewBanner({
  previewAs,
  version,
  sample,
  samplesPending,
  device,
}: {
  previewAs: PreviewAs;
  version: number | null;
  sample: SampleOption | null;
  samplesPending: boolean;
  device: DeviceKind;
}) {
  const { t } = useI18n('entities');
  return (
    <div
      className={clsx(
        'mx-auto mb-2 flex flex-wrap items-center gap-x-2 gap-y-1 rounded-lg border px-2.5 py-1.5',
        'border-[var(--surface-border)] bg-[var(--surface-bg)]'
      )}
      style={{ maxWidth: DEVICE_WIDTHS[device] }}
      role="status"
      data-testid="preview-banner"
      data-preview-as={previewAs}
    >
      <span className="text-micro-2 font-extrabold uppercase text-ev-micro-muted">
        {previewAs === 'published' && version !== null
          ? t('VIEW_BUILDER.PREVIEW.AS_PUBLISHED_VERSION', { version })
          : t(
              previewAs === 'published'
                ? 'VIEW_BUILDER.PREVIEW.AS_PUBLISHED'
                : 'VIEW_BUILDER.PREVIEW.AS_DRAFT'
            )}
      </span>
      <span className="text-[11px] text-text" data-testid="preview-subject">
        {sample !== null
          ? t('VIEW_BUILDER.PREVIEW.SUBJECT', {
              name: sample.entity.name || sample.entity.id,
            })
          : t(
              samplesPending
                ? 'VIEW_BUILDER.PREVIEW.SAMPLES_PENDING'
                : 'VIEW_BUILDER.PREVIEW.NO_ENTITIES'
            )}
      </span>
      {/*
        Said every time the surface is open, not once per session: an author who left the
        preview up and came back to it needs the fact on screen, and it is one line.
      */}
      <span className="text-micro-1 text-ev-micro-muted" data-testid="preview-live-note">
        {sample !== null
          ? t('VIEW_BUILDER.PREVIEW.LIVE_NOTE')
          : t('VIEW_BUILDER.PREVIEW.STRUCTURE_ONLY_NOTE')}
      </span>
    </div>
  );
}

export { PREVIEW_RUNG };
