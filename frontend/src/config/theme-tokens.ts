/**
 * Theme token registry — the single source of truth for every CSS variable
 * the theme system emits and owns.
 *
 * Each entry maps a CSS variable to how a token override applies to a
 * `ResolvedTheme`:
 *
 * - `{ group, field }`   — backed by a structured ResolvedTheme field; an
 *                          override rewrites that field so downstream
 *                          derivations (hover states, contrast-safe text,
 *                          data-table accents) recompute coherently.
 * - `{ group: 'surface', field }` — visual-mode dependent: applies to
 *                          `glass[field]` in glass mode / `solid[field]`
 *                          in solid mode (where the field exists).
 * - `{ group: 'css' }`   — emitted by resolveToCSS but computed/derived
 *                          (no structured field); an override applies as a
 *                          final CSS-variable replacement.
 *
 * Completeness is pinned by a test asserting this registry matches
 * `Object.keys(resolveToCSS(...))` exactly. If you add a `vars[...]`
 * assignment in resolveToCSS, add it here (and vice versa) or that test
 * fails.
 *
 * Anything NOT in this registry is not managed by the theme system:
 * `applyTokenOverrides` logs and ignores unknown keys.
 */

// Mapping types

export type TokenMapping =
  | { readonly group: 'colors'; readonly field: string }
  | { readonly group: 'status'; readonly field: string }
  | { readonly group: 'card'; readonly field: string }
  | { readonly group: 'entity'; readonly field: string }
  | { readonly group: 'panel'; readonly field: string }
  | { readonly group: 'dataTable'; readonly field: string }
  | { readonly group: 'typography'; readonly field: string; readonly numeric?: boolean }
  | { readonly group: 'surface'; readonly field: string; readonly numeric?: boolean }
  | { readonly group: 'css' };

const css = { group: 'css' } as const;

// Registry

export const THEME_TOKEN_FIELDS: Readonly<Record<string, TokenMapping>> = {
  '--color-primary': { group: 'colors', field: 'primary' },
  '--color-secondary': { group: 'colors', field: 'secondary' },
  '--color-accent': { group: 'colors', field: 'accent' },
  '--color-background': { group: 'colors', field: 'background' },
  '--color-surface': { group: 'colors', field: 'surface' },
  '--color-border': { group: 'colors', field: 'border' },
  '--color-text': { group: 'colors', field: 'text' },
  '--color-text-secondary': { group: 'colors', field: 'textSecondary' },

  '--color-primary-hover': css,
  '--color-primary-active': css,
  '--color-primary-subtle': css,
  '--color-primary-subtle-hover': css,
  '--color-primary-text': css,
  '--color-text-on-primary': css,
  '--color-secondary-text': css,
  '--color-primary-glow': css,
  '--color-focus-ring': css,
  '--color-text-tertiary': css,
  '--color-surface-variant': css,

  '--color-danger': { group: 'status', field: 'danger' },
  '--color-success': { group: 'status', field: 'success' },
  '--color-warning': { group: 'status', field: 'warning' },
  '--color-danger-hover': css,
  '--color-text-on-danger': css,

  // --- Surface tiers (visual-mode dependent GlassConfig/SolidConfig fields) ---
  '--surface-bg': { group: 'surface', field: 'background' },
  '--surface-border': { group: 'surface', field: 'border' },
  '--surface-bg-hover': { group: 'surface', field: 'hoverBackground' },
  '--surface-border-hover': { group: 'surface', field: 'hoverBorder' },
  '--surface-shadow': { group: 'surface', field: 'shadow' },
  '--surface-blur': css,
  '--surface-elevated-bg': css,
  '--surface-elevated-blur': css,
  '--surface-elevated-border': css,
  '--surface-elevated-shadow': css,
  // Overlay tier — the elevated tier flattened over the page, so a floating
  // panel stays legible over another node, a list row or a thumbnail. Derived in
  // resolveToCSS, never authored per theme.
  '--surface-overlay-bg': css,
  '--surface-overlay-border': css,
  '--surface-saturate': { group: 'surface', field: 'saturate' },
  '--surface-elevated-saturate': { group: 'surface', field: 'elevatedSaturate' },
  '--surface-inner-shadow': { group: 'surface', field: 'innerShadow' },
  '--surface-noise-opacity': { group: 'surface', field: 'noiseOpacity', numeric: true },
  // Split-channel + derived shadow tokens (computed in resolveToCSS from the
  // active glass/solid config; formerly set imperatively by ThemeContext).
  '--surface-bg-rgb': css,
  '--surface-bg-alpha': css,
  '--surface-border-rgb': css,
  '--surface-border-alpha': css,
  '--surface-elevated-inner-shadow': css,
  '--surface-bottom-shadow': css,

  '--card-background': { group: 'card', field: 'background' },
  '--card-border': { group: 'card', field: 'border' },
  '--card-hover-background': { group: 'card', field: 'hoverBackground' },
  '--card-hover-border': { group: 'card', field: 'hoverBorder' },
  '--card-footer-background': { group: 'card', field: 'footerBackground' },
  '--card-footer-border': { group: 'card', field: 'footerBorder' },
  '--card-media-background': { group: 'card', field: 'mediaBackground' },
  '--card-media-placeholder': { group: 'card', field: 'mediaPlaceholder' },
  '--card-media-icon': { group: 'card', field: 'mediaIcon' },
  '--card-badge-background': { group: 'card', field: 'badgeBackground' },
  '--card-badge-text': { group: 'card', field: 'badgeText' },
  '--card-selected-ring': { group: 'card', field: 'selectedRing' },

  // --- Card extension tokens (asset-card redesign) ---
  // Derived in resolveToCSS by deriveCardExtensionTokens() from the palette
  // (status hues, primary, text, background) via ensureTextContrast — no
  // structured ResolvedTheme field, so overrides apply as final CSS values.
  '--card-status-restricted-bg': css,
  '--card-status-restricted-text': css,
  '--card-status-processing-bg': css,
  '--card-status-processing-text': css,
  '--card-status-failed-bg': css,
  '--card-status-failed-text': css,
  '--card-status-pending-bg': css,
  '--card-status-pending-text': css,
  '--card-progress-track': css,
  '--card-progress-fill': css,
  '--card-actionbar-bg': css,
  '--card-actionbar-border': css,
  '--card-actionbar-icon': css,
  '--card-actionbar-icon-active': css,
  '--card-metadata-label': css,
  '--card-metadata-value': css,

  // --- Entity-view feature tokens (`--ev-*`) ---
  // Derived in resolveToCSS by deriveFeatureTokens() from the design-system spec's
  // light/dark reference seeds, clamped per role (3:1 non-text for the
  // selection ring / marker ground / pin ring, 4.5:1 text for the graph labels
  // and the two chip inks) against the surface each one actually sits on. No
  // structured ResolvedTheme field, so overrides apply as final CSS values.
  //
  // NOTE: the mode-INVARIANT `--identity-*` RAW hues are deliberately absent —
  // they are entity-type identity DATA declared once in index.css `:root`, not
  // theme-owned tokens. Their derived `-ink` counterparts below ARE theme-owned;
  // see config/identity-hues.ts for the split.
  '--ev-selection': css,
  '--ev-graph-node-label': css,
  '--ev-graph-edge-label': css,
  // Graph STROKES — unclamped by design, like `--ev-marker-ground`:
  // an edge's meaning rides on its label, which is clamped. See deriveFeatureTokens.
  '--ev-graph-edge': css,
  '--ev-graph-edge-anchored': css,
  '--ev-graph-chip-border': css,
  '--ev-marker-ground': css,
  '--ev-pin-ring': css,
  '--ev-flag-superseded': css,
  '--ev-flag-superseded-bg': css,
  '--ev-accent-positive': css,
  '--ev-accent-positive-bg': css,
  // The micro-safe muted text tier. `--color-text-tertiary` fails AA over the
  // surface tier in 16 of 28 theme × mode combos, so micro-tier muted text
  // binds to this instead — never to `text-text-tertiary`.
  '--ev-micro-muted': css,
  // The five-step categorical ramp (map pin category rings, timeline bar borders).
  // Clamped 3:1 non-text against `--ev-marker-ground`,
  // the ground every one of them sits on, exactly like `--ev-pin-ring`.
  '--ev-cat-1': css,
  '--ev-cat-2': css,
  '--ev-cat-3': css,
  '--ev-cat-4': css,
  '--ev-cat-5': css,

  // --- Identity INK (`--identity-*-ink`) ---
  // The paintable half of the identity raw/ink split (the same shape as the
  // `--tier-*-raw` / `--tier-*-ink` pairs in index.css). Derived in
  // resolveToCSS by deriveIdentityInkTokens(), which clamps each mode-invariant
  // raw hue to 3:1 non-text against the RESOLVED surface tier. `text-identity-*`
  // and `ring-identity-*` resolve these, not the raw hues.
  '--identity-episode-ink': css,
  '--identity-season-ink': css,
  '--identity-series-ink': css,
  '--identity-person-ink': css,
  '--identity-location-ink': css,
  '--identity-event-ink': css,
  '--identity-topic-ink': css,
  '--identity-story-ink': css,
  '--identity-asset-ink': css,

  // --- Node settings panel (`--field-*`) ---
  // Derived in resolveToCSS by deriveFieldPanelTokens(): the group card and box
  // fills, the box hairline, and the open-group outlines, which follow the
  // schema's primary and are clamped to 3:1 against the card.
  '--field-group-card': css,
  '--field-box-bg': css,
  '--field-box-edge': css,
  '--field-group-outline': css,
  '--field-group-problem-outline': css,

  '--entity-person-gradient-from': { group: 'entity', field: 'personGradientFrom' },
  '--entity-person-gradient-to': { group: 'entity', field: 'personGradientTo' },
  '--entity-org-gradient-from': { group: 'entity', field: 'orgGradientFrom' },
  '--entity-org-gradient-to': { group: 'entity', field: 'orgGradientTo' },
  '--entity-location-gradient-from': { group: 'entity', field: 'locationGradientFrom' },
  '--entity-location-gradient-to': { group: 'entity', field: 'locationGradientTo' },
  '--entity-interview-gradient-from': { group: 'entity', field: 'interviewGradientFrom' },
  '--entity-interview-gradient-to': { group: 'entity', field: 'interviewGradientTo' },
  '--entity-default-gradient-from': { group: 'entity', field: 'defaultGradientFrom' },
  '--entity-default-gradient-to': { group: 'entity', field: 'defaultGradientTo' },

  '--panel-background': { group: 'panel', field: 'background' },
  '--panel-border': { group: 'panel', field: 'border' },
  '--panel-header-background': { group: 'panel', field: 'headerBackground' },
  '--panel-header-border': { group: 'panel', field: 'headerBorder' },
  '--panel-section-background': { group: 'panel', field: 'sectionBackground' },
  '--panel-section-border': { group: 'panel', field: 'sectionBorder' },
  '--panel-input-background': { group: 'panel', field: 'inputBackground' },
  '--panel-input-border': { group: 'panel', field: 'inputBorder' },

  '--dt-row-selected-bg': { group: 'dataTable', field: 'rowSelectedBg' },
  '--dt-row-selected-hover-bg': { group: 'dataTable', field: 'rowSelectedHoverBg' },
  '--dt-row-hover-bg': { group: 'dataTable', field: 'rowHoverBg' },
  '--dt-header-bg': { group: 'dataTable', field: 'headerBg' },
  '--dt-group-bg': { group: 'dataTable', field: 'groupBg' },
  '--dt-group-hover-bg': { group: 'dataTable', field: 'groupHoverBg' },
  '--dt-group-expanded-bg': { group: 'dataTable', field: 'groupExpandedBg' },
  '--dt-sort-color': { group: 'dataTable', field: 'sortColor' },
  '--dt-focus-ring': { group: 'dataTable', field: 'focusRing' },
  '--dt-focus-ring-offset': { group: 'dataTable', field: 'focusRingOffset' },
  '--dt-resize-handle': { group: 'dataTable', field: 'resizeHandle' },
  '--dt-resize-handle-active': { group: 'dataTable', field: 'resizeHandleActive' },
  '--dt-border-subtle': { group: 'dataTable', field: 'borderSubtle' },
  '--dt-border-medium': { group: 'dataTable', field: 'borderMedium' },
  '--dt-text-primary': { group: 'dataTable', field: 'textPrimary' },
  '--dt-text-secondary': { group: 'dataTable', field: 'textSecondary' },
  '--dt-text-muted': { group: 'dataTable', field: 'textMuted' },
  '--dt-status-success-bg': { group: 'dataTable', field: 'statusSuccessBg' },
  '--dt-status-success-text': { group: 'dataTable', field: 'statusSuccessText' },
  '--dt-status-warning-bg': { group: 'dataTable', field: 'statusWarningBg' },
  '--dt-status-warning-text': { group: 'dataTable', field: 'statusWarningText' },
  '--dt-status-error-bg': { group: 'dataTable', field: 'statusErrorBg' },
  '--dt-status-error-text': { group: 'dataTable', field: 'statusErrorText' },
  '--dt-status-info-bg': { group: 'dataTable', field: 'statusInfoBg' },
  '--dt-status-info-text': { group: 'dataTable', field: 'statusInfoText' },
  '--dt-status-neutral-bg': { group: 'dataTable', field: 'statusNeutralBg' },
  '--dt-status-neutral-text': { group: 'dataTable', field: 'statusNeutralText' },

  '--wf-edge-color': css,
  '--wf-node-header-bg': css,
  '--wf-status-running-border': css,
  '--wf-status-running-ring': css,
  '--wf-status-running-bg': css,
  '--wf-status-success-border': css,
  '--wf-status-success-ring': css,
  '--wf-status-success-bg': css,
  '--wf-status-error-border': css,
  '--wf-status-error-ring': css,
  '--wf-status-error-bg': css,
  '--wf-selection-bg': css,
  '--wf-minimap-mask': css,
  '--drag-handle-color': css,
  '--drag-handle-hover-color': css,
  '--drag-placeholder-bg': css,
  '--drag-placeholder-border': css,

  // Marker/lane colours are NOT theme CSS variables. They resolve to concrete
  // strings via `config/marker-colors.ts` because Konva-drawn marker bars cannot
  // read a custom property. See theme-resolver's note at the emission site.

  '--font-display': { group: 'typography', field: 'displayFont' },
  '--font-body': { group: 'typography', field: 'bodyFont' },
  '--font-heading-weight': { group: 'typography', field: 'headingWeight', numeric: true },
  '--font-body-weight': { group: 'typography', field: 'bodyWeight', numeric: true },
  '--font-heading-tracking': { group: 'typography', field: 'headingTracking' },
  '--font-body-tracking': { group: 'typography', field: 'bodyTracking' },
};

/**
 * The complete set of CSS variable names the theme system owns.
 * Override keys outside this set are logged and ignored.
 */
export const THEME_TOKEN_KEYS: ReadonlySet<string> = new Set(Object.keys(THEME_TOKEN_FIELDS));

/** Type guard: is this CSS variable managed by the theme system? */
export function isThemeTokenKey(key: string): boolean {
  return THEME_TOKEN_KEYS.has(key);
}
