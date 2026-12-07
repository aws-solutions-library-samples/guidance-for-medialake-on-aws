/**
 * `EntityTypeChip` — icon + tint + text label. All three, always.
 *
 * The identity rule and `config/identity-hues.ts` both state the rule the same way:
 * identity drives the icon, the ring and the background tint ONLY, and every
 * identified thing renders a text label beside its icon. Two tenant types are
 * allowed to collide on one hue precisely because the label disambiguates them —
 * so a chip without a label is not a smaller chip, it is a broken one.
 *
 * ## The "4.5:1 auto-fallback", and why this component does not call it
 *
 * `identityTintOrFallback(slug, alpha, textHex, backdropHex)` needs the RESOLVED
 * OPAQUE text and backdrop colours. A component has neither: it renders inside a
 * glass surface whose effective backdrop is the composite of a theme tier over
 * the page background, and inventing values to pass would be a false
 * implementation of the rule — it would return an answer about colours that are
 * not on screen.
 *
 * The rule is satisfied by construction plus a gate instead, and the chain is
 * short enough to state in full:
 *
 * - `identityHueFor` is TOTAL onto the hue set the gate measures — every slug in
 *   the open space, seeded or hashed, resolves to one of those same eight hues
 *   (`__tests__/identity.test.tsx` asserts the emitted hues are a subset of the
 *   GATED hues, so the chain is closed rather than assumed);
 * - `config/__tests__/contrast-audit.test.ts` measures those eight at the .28 and
 *   .16 tint alphas across 14 themes × 2 colour modes × 2 `reduceEffects`
 *   settings and asserts every one clears 4.5:1 **unconditionally** — the row
 *   named "…clears AA with no fallback escape". It calls `identityTint`, which is
 *   exactly what this component paints;
 * - therefore the tint this chip paints is always above the floor, and the
 *   fallback branch is unreachable at runtime.
 *
 * That gate used to skip a hue when `identityTintOrFallback` returned `null`,
 * which made it prove the DISJUNCTION "AA **or** the fallback dropped the tint" —
 * a guarantee conditional on a fallback no caller here implements. It measured
 * green with 6 of 8 hues below AA. The unconditional row replaced it (found in
 * review); the disjunctive row survives beside it, named for the future
 * caller it is actually about.
 *
 * **Do not "fix" this by calling `identityTintOrFallback` with fabricated
 * colours,** and do not reintroduce a `continue` into that gate row. The worst
 * measured margin is 4.700 (nord / dark / reduceEffects=true, person teal at
 * α=.28) — 0.200 of headroom, so the honest response to a failure there is to
 * restore the palette margin.
 */

import { clsx } from 'clsx';
import { DynamicIcon } from '@/shared/utils/iconMap';
import { identitySurface } from './identityClasses';
import { useEntityIdentity, type EntityIdentity } from './useEntityIdentity';

interface EntityTypeChipProps {
  /**
   * A pre-resolved identity. Pass this when the caller already resolved the
   * catalog (the breadcrumb resolves every crumb from one read); omit it and
   * pass `slug` for the ordinary single-chip case.
   */
  identity?: EntityIdentity;
  slug?: string;
  /** `sm` for inline crumbs, `md` for the page header row. */
  size?: 'sm' | 'md';
  className?: string;
  'data-testid'?: string;
}

/**
 * Render one entity type as icon + tint + label.
 *
 * The label is plain text children, so an authored `displayName` is escaped at
 * the component boundary and rendered as entered.
 */
export function EntityTypeChip({ identity, ...rest }: EntityTypeChipProps) {
  /*
    A dispatcher, so a caller that ALREADY has the identity does not consult the catalog.

    This used to call `useEntityIdentity` unconditionally with the comment "the catalog query
    is shared, so this costs nothing extra". That is true of the network and false of the
    DEPENDENCY: the hook needs a `QueryClient`, so every host of this chip inherited
    react-query whether it needed it or not. The entity card hands the identity in
    (a grid of 60 cards resolves the catalog ONCE via `useEntityIdentityResolver`) and could
    not be rendered without a provider — and the card grid needs none of its own.

    Exactly the shape `ViewHandoffOffer` hit, and the same fix: hooks cannot be
    called conditionally, so the gate is a COMPONENT BOUNDARY. Each branch below calls a fixed
    set of hooks; the branch itself is on props.
  */
  if (identity) return <ChipBody value={identity} {...rest} />;
  return <ChipBySlug {...rest} />;
}

/** The `slug`-only path: resolve the catalog, then render. */
function ChipBySlug({ slug, ...rest }: Omit<EntityTypeChipProps, 'identity'>) {
  const resolved = useEntityIdentity(slug ?? '');
  return <ChipBody value={resolved} {...rest} />;
}

function ChipBody({
  value,
  size = 'md',
  className,
  'data-testid': testId = 'entity-type-chip',
}: Omit<EntityTypeChipProps, 'identity' | 'slug'> & { value: EntityIdentity }) {
  const surface = identitySurface(value.slug);

  return (
    <span
      data-testid={testId}
      data-identity-slug={value.slug}
      data-identity-slot={surface.slot ?? ''}
      className={clsx(
        'inline-flex shrink-0 items-center gap-1.5 rounded-md ring-1',
        size === 'sm' ? 'px-1.5 py-0.5 text-[10px]' : 'px-2 py-1 text-[11px]',
        'font-bold',
        surface.className,
        className
      )}
      style={surface.style}
    >
      <DynamicIcon
        icon={value.icon}
        aria-hidden="true"
        className={size === 'sm' ? 'size-3' : 'size-3.5'}
      />
      {/* The label never takes the hue: `text-text` on top of the tint is the
          pair the contrast gate measures. */}
      <span className="truncate text-text">{value.label}</span>
    </span>
  );
}
