/**
 * Surface utility — returns Tailwind classes for themed non-interactive surfaces.
 *
 * The same classes produce translucent+blurred output in glass mode and
 * opaque output in solid mode, driven entirely by CSS variable values
 * set on `:root` by ThemeContext. No runtime glass/solid branching here.
 */

import { clsx } from 'clsx';

// Types

export type SurfaceVariant =
  | 'card'
  | 'raised'
  | 'panel'
  | 'modal'
  | 'overlay'
  | 'tooltip'
  | 'dropdown'
  | 'input';

export interface SurfaceOptions {
  hover?: boolean;
  active?: boolean;
  rounded?: 'sm' | 'md' | 'lg' | 'xl' | '2xl' | 'full';
}

/**
 * Static class lookup — Tailwind's scanner cannot see template literals like
 * `rounded-${rounded}`, so every variant must appear here as a full literal.
 */
const ROUNDED_CLASSES: Record<NonNullable<SurfaceOptions['rounded']>, string> = {
  sm: 'rounded-sm',
  md: 'rounded-md',
  lg: 'rounded-lg',
  xl: 'rounded-xl',
  '2xl': 'rounded-2xl',
  full: 'rounded-full',
};

// surfaceClasses()

/**
 * Returns Tailwind classes for a themed surface.
 *
 * @param variant - Surface type (defaults to `'card'`)
 * @param options - Optional modifiers: hover lift, rounded size
 * @returns Space-separated Tailwind class string (always non-empty)
 */
export function surfaceClasses(
  variant: SurfaceVariant = 'card',
  options: SurfaceOptions = {}
): string {
  const { hover = false, rounded = 'xl' } = options;

  // Inputs are recessed solid "wells", NOT glass. Omitting the backdrop blur and
  // grain (and using dedicated --input-* tokens) keeps form fields high-contrast
  // when nested inside a glass panel/modal, instead of muddy glass-on-glass.
  if (variant === 'input') {
    return clsx(
      'border',
      ROUNDED_CLASSES[rounded],
      'transition-[background-color,border-color,box-shadow] duration-300',
      'bg-[var(--input-bg,var(--surface-bg))]',
      'border-[var(--input-border,var(--surface-border))]',
      'shadow-[var(--input-inner-shadow)]',
      'focus-within:border-[var(--input-border-focus,var(--color-primary))]'
    );
  }

  // A tooltip and an overlay have the same obligation — both float over content
  // the surface cannot know about — so a tooltip IS the overlay tier, plus its
  // own padding. This is what stops a hover card over a list, a node, or an
  // image from stacking its text on top of the text behind it.
  if (variant === 'tooltip') {
    return clsx(surfaceClasses('overlay', { rounded }), 'px-3 py-2 text-sm');
  }

  // A panel that floats over ARBITRARY content — a card anchored to a workflow
  // port, a menu over a node, a badge over a thumbnail. Every glass tier borrows
  // its legibility from the page background; this one cannot, because what sits
  // behind it is another piece of UI with its own text. So it is OPAQUE and,
  // like `raised`, carries no backdrop blur: blurring is what turns the node
  // behind it into a grey wash that competes with its own type. Depth comes from
  // the elevated shadow instead.
  if (variant === 'overlay') {
    return clsx(
      'border',
      ROUNDED_CLASSES[rounded],
      'transition-[background-color,border-color,box-shadow] duration-300',
      'bg-surface-overlay',
      'border-surface-overlay',
      'shadow-[var(--surface-elevated-inner-shadow),0_8px_32px_var(--surface-elevated-shadow)]'
    );
  }

  // Level-2 "object resting on glass". Opaque-ish fill + edge-light + drop shadow,
  // and deliberately NO backdrop blur or grain — depth reads from elevation, not
  // from another translucent layer. This is the right tier to nest inside a
  // glass `card`/`panel`/`modal` without the muddy glass-on-glass effect.
  if (variant === 'raised') {
    return clsx(
      'border',
      ROUNDED_CLASSES[rounded],
      'transition-[background-color,border-color,box-shadow,transform] duration-300',
      'bg-[var(--surface-raised-bg,var(--surface-bg))]',
      'border-[var(--surface-raised-border,var(--surface-border))]',
      'shadow-[var(--surface-raised-shadow)]',
      hover &&
        'hover:-translate-y-0.5 hover:shadow-[var(--surface-raised-shadow-hover,var(--surface-raised-shadow))]'
    );
  }

  // Panel and modal variants supply their OWN bg/border tokens. They must not
  // also receive the base surface bg/border: two same-property utilities on
  // one element are resolved by stylesheet order (which Tailwind sorts, not
  // the class list), and the base `bg-[var(--surface-bg)]` happens to sort
  // later — silently overriding the variant token.
  const ownsBgBorder = variant === 'panel' || variant === 'modal';

  const base = clsx(
    'surface-backdrop',
    'surface-noise',
    'border',
    'transition-all duration-300',
    !ownsBgBorder && 'bg-[var(--surface-bg)]',
    !ownsBgBorder && 'border-[var(--surface-border)]',
    ROUNDED_CLASSES[rounded]
  );

  const hoverClasses = hover
    ? 'hover:bg-[var(--surface-bg-hover)] hover:border-[var(--surface-border-hover)] hover:-translate-y-0.5'
    : '';

  const variantMap: Record<SurfaceVariant, string> = {
    card: clsx(
      'shadow-[var(--surface-inner-shadow),var(--surface-bottom-shadow),0_4px_16px_var(--surface-shadow)]',
      hover &&
        'hover:shadow-[var(--surface-inner-shadow),var(--surface-bottom-shadow),0_8px_24px_var(--surface-shadow)]'
    ),
    // Theme token is --panel-background (set by resolveToCSS + :root); the
    // previous --panel-bg name was never defined anywhere, so panels silently
    // fell back to the generic glass surface color.
    panel:
      'bg-[var(--panel-background,var(--surface-bg))] border-[var(--panel-border,var(--surface-border))]',
    modal: clsx(
      'surface-elevated-backdrop',
      'bg-[var(--surface-elevated-bg)]',
      'border-[var(--surface-elevated-border)]',
      'shadow-[var(--surface-elevated-inner-shadow),var(--surface-bottom-shadow),0_8px_32px_var(--surface-elevated-shadow)]'
    ),
    dropdown:
      'shadow-[var(--surface-inner-shadow),var(--surface-bottom-shadow),0_8px_32px_var(--surface-shadow)]',
    // Handled by early returns above (the flat, non-glass tiers). These entries
    // exist only to satisfy the Record type.
    input: '',
    raised: '',
    overlay: '',
    tooltip: '',
  };

  return clsx(base, hoverClasses, variantMap[variant]);
}
