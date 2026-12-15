import type { Config } from 'tailwindcss';

const config: Config = {
  darkMode: 'class',
  future: {
    hoverOnlyWhenSupported: true,
  },
  theme: {
    extend: {
      /**
       * Animation Utilities
       *
       * These animation utilities reference keyframes defined in index.css.
       * The keyframes are the single source of truth for animation definitions.
       *
       * Naming Convention:
       * - Shared: descriptive-name (aurora-shift, float-orb)
       * - Theme-specific: {theme}-{animation} (neon-grid, waves-sphere-float)
       *
       * @see index.css for keyframe definitions
       */
      animation: {
        // Shared animations
        'aurora-shift': 'aurora-shift 10s infinite',
        'rotate-gradient': 'rotate-gradient 25s infinite linear',
        'float-orb': 'float-orb 22s infinite ease-in-out',
        'sidebar-aurora': 'sidebar-aurora 18s ease-in-out infinite',
        'pulse-badge': 'pulse-badge 2s infinite',
        'fade-in-up': 'fadeInUp 0.6s ease-out',
        'fade-in': 'fadeIn 0.3s ease-out',
        'slide-in-left': 'slideInLeft 0.3s ease-out',
        'slide-in-right': 'slideInRight 0.3s ease-out',
        'card-enter': 'card-enter 0.3s ease-out both',
        // Neon theme animations
        // Neon (toned down): faint grid + three slow washes only
        'neon-grid': 'neon-grid 40s linear infinite',
        'neon-float-1': 'neon-float-1 24s ease-in-out infinite',
        'neon-float-2': 'neon-float-2 30s ease-in-out infinite',
        'neon-float-3': 'neon-float-3 36s ease-in-out infinite',
        // Waves theme animations
        'waves-motion': 'waves-motion 30s linear infinite',
        'waves-sphere-float': 'waves-sphere-float 20s ease-in-out infinite',
        'waves-sphere-pulse': 'waves-sphere-pulse 8s ease-in-out infinite',
        'waves-sphere-drift-1': 'waves-sphere-drift-1 25s ease-in-out infinite',
        'waves-sphere-drift-2': 'waves-sphere-drift-2 30s ease-in-out infinite',
        'waves-sphere-drift-3': 'waves-sphere-drift-3 35s ease-in-out infinite',
        // Silk theme animations
        'silk-ribbon-flow-1': 'silk-ribbon-flow-1 20s ease-in-out infinite',
        'silk-ribbon-flow-2': 'silk-ribbon-flow-2 25s ease-in-out infinite',
        'silk-ribbon-flow-3': 'silk-ribbon-flow-3 30s ease-in-out infinite',
        'silk-node-pulse-1': 'silk-node-pulse-1 4s ease-in-out infinite',
        'silk-node-pulse-2': 'silk-node-pulse-2 5s ease-in-out infinite',
        'silk-node-pulse-3': 'silk-node-pulse-3 6s ease-in-out infinite',
        'silk-node-drift': 'silk-node-drift 15s ease-in-out infinite',
      },
      // Note: Keyframes are defined in index.css as the single source of truth
      fontFamily: {
        display: 'var(--font-display)',
        body: 'var(--font-body)',
      },
      /**
       * Micro type scale — mono/uppercase MACHINE labels only (type tags, edge
       * labels, binding source tags, counts, provenance), never body copy.
       *
       * There is no `fontSize` key otherwise: the Tailwind v4 default scale is
       * in force and `text-xs` (12px) is its floor, so these three tiers are
       * the only way to render below it without an arbitrary `text-[10px]`.
       *
       * Declared in **rem, not px**, so browser zoom and a user's root
       * font-size setting still scale them. Sizes are deliberately below the
       * common 10px legibility floor, which makes two rules non-negotiable:
       *
       * 1. AA contrast (4.5:1) is mandatory at ALL THREE tiers. Micro text is
       *    still NORMAL text for WCAG — the 3:1 large-text exemption needs
       *    ≥18.66px bold / 24px, which nothing here comes close to. Enforced
       *    by config/__tests__/contrast-audit.test.ts.
       * 2. **No fixed-height containers on micro text.** At 200% zoom these
       *    grow past any px-height chip or row you put them in and clip. Let
       *    the container size to its content (padding, not height).
       *
       * Tracking follows the DESIGN spine: micro-2 is the uppercase table-`th`
       * tier and needs .09em to stay readable at 8.5px.
       */
      fontSize: {
        'micro-1': ['0.59375rem', { lineHeight: '0.875rem', letterSpacing: '0.02em' }], // 9.5px
        'micro-2': ['0.53125rem', { lineHeight: '0.75rem', letterSpacing: '0.09em' }], // 8.5px — uppercase
        'micro-3': ['0.46875rem', { lineHeight: '0.6875rem', letterSpacing: '0.04em' }], // 7.5px — mono
      },
      backdropBlur: {
        xs: '2px',
      },
      colors: {
        // Semantic colors from CSS variables (theme-aware)
        primary: 'var(--color-primary)',
        secondary: 'var(--color-secondary)',
        accent: 'var(--color-accent)',
        danger: 'var(--color-danger)',
        success: 'var(--color-success)',
        warning: 'var(--color-warning)',
        background: 'var(--color-background)',
        /**
         * Surface color tokens — combines the base semantic surface color with
         * split-channel architecture tokens for glass/solid visual modes.
         *
         * `bg-surface` uses the base semantic surface color (--color-surface).
         * `bg-surface-bg`, `border-surface-border`, etc. reference --surface-*
         * CSS variables set on :root by ThemeContext. The same tokens produce
         * translucent+blurred output in glass mode and opaque output in solid
         * mode, driven entirely by CSS variable values.
         *
         * Usage:
         * - bg-surface: Base semantic surface color
         * - bg-surface-bg: Composed surface background (rgba in glass, rgb in solid)
         * - border-surface-border: Surface border color
         * - bg-surface-bg-hover: Hover background
         * - border-surface-border-hover: Hover border
         * - bg-surface-elevated-bg: Modal/drawer background
         * - border-surface-elevated-border: Modal/drawer border
         */
        surface: {
          DEFAULT: 'var(--color-surface)',
          /** Subtle alternate fill for inline containers (code chips, hover rows) */
          variant: 'var(--color-surface-variant)',
          bg: 'var(--surface-bg)',
          border: 'var(--surface-border)',
          'bg-hover': 'var(--surface-bg-hover)',
          'border-hover': 'var(--surface-border-hover)',
          shadow: 'var(--surface-shadow)',
          'elevated-bg': 'var(--surface-elevated-bg)',
          'elevated-border': 'var(--surface-elevated-border)',
          'elevated-shadow': 'var(--surface-elevated-shadow)',
          /**
           * Level-2 "raised" tier — opaque object resting ON glass. Use for
           * chips/cards/sub-sections nested inside a glass panel or modal
           * instead of stacking another translucent bg-surface-bg layer.
           */
          'raised-bg': 'var(--surface-raised-bg)',
          'raised-border': 'var(--surface-raised-border)',
        },
        border: 'var(--color-border)',
        text: {
          DEFAULT: 'var(--color-text)',
          secondary: 'var(--color-text-secondary)',
          /**
           * Quieter than secondary — timestamps, counts, helper text.
           *
           * NOT usable below `text-xs`. It is textSecondary at 75% alpha and
           * measures 2.87–4.49:1 over the surface tier in 16 of 28 theme × mode
           * combos (worst aurora light 2.96:1), which is fine as a de-emphasis
           * at ≥12px but fails AA outright at micro sizes, where WCAG grants no
           * large-text exemption. At micro-1 / micro-2 / micro-3 use
           * `text-ev-micro-muted` (clamped to 4.5:1 by construction).
           */
          tertiary: 'var(--color-text-tertiary)',
        },
        /**
         * Card extension tokens — derived per theme × mode by
         * deriveCardExtensionTokens() in config/theme-resolver.ts and
         * registered in config/theme-tokens.ts.
         */
        card: {
          'status-restricted': 'var(--card-status-restricted-bg)',
          'status-restricted-text': 'var(--card-status-restricted-text)',
          'status-processing': 'var(--card-status-processing-bg)',
          'status-processing-text': 'var(--card-status-processing-text)',
          'status-failed': 'var(--card-status-failed-bg)',
          'status-failed-text': 'var(--card-status-failed-text)',
          'status-pending': 'var(--card-status-pending-bg)',
          'status-pending-text': 'var(--card-status-pending-text)',
          'progress-track': 'var(--card-progress-track)',
          'progress-fill': 'var(--card-progress-fill)',
          actionbar: 'var(--card-actionbar-bg)',
          'actionbar-border': 'var(--card-actionbar-border)',
          'actionbar-icon': 'var(--card-actionbar-icon)',
          'actionbar-icon-active': 'var(--card-actionbar-icon-active)',
          'metadata-label': 'var(--card-metadata-label)',
          'metadata-value': 'var(--card-metadata-value)',
        },
        /**
         * Per-entity-type identity — a raw/ink PAIR, the same shape as the
         * `--tier-*-raw` / `--tier-*-ink` status pairs in index.css.
         *
         * **The rule: raw = tints and fills, ink = glyphs, rings and borders.**
         *
         * - `identity-{type}` → the INK (`--identity-{type}-ink`). Theme-derived
         *   and clamped to 3:1 non-text against the resolved surface tier. The
         *   bare name is the ink on purpose: the utility a component reaches for
         *   first has to be the safe one.
         * - `identity-{type}-raw` → the RAW seed hue (`--identity-{type}`).
         *   MODE-INVARIANT, declared once in index.css `:root` with no
         *   `:root.light` counterpart, because the hue IS the type's identity.
         *   Only for tints and fills, where the alpha wash does the work and a
         *   text label carries the meaning. Painting it as a glyph or a ring is
         *   the bug the pair exists to prevent — all nine seeds measure
         *   1.10:1 – 2.98:1 on a light theme's surface tier.
         *
         * `identity-asset` is a KIND, not an entity type — assets are never
         * re-coloured per type.
         *
         * Usage: text-identity-episode / ring-identity-episode (ink),
         *        bg-identity-episode-raw/28 (tint).
         *
         * See config/identity-hues.ts for the full contract.
         */
        identity: {
          episode: 'var(--identity-episode-ink)',
          season: 'var(--identity-season-ink)',
          series: 'var(--identity-series-ink)',
          person: 'var(--identity-person-ink)',
          location: 'var(--identity-location-ink)',
          event: 'var(--identity-event-ink)',
          topic: 'var(--identity-topic-ink)',
          story: 'var(--identity-story-ink)',
          asset: 'var(--identity-asset-ink)',
          'episode-raw': 'var(--identity-episode)',
          'season-raw': 'var(--identity-season)',
          'series-raw': 'var(--identity-series)',
          'person-raw': 'var(--identity-person)',
          'location-raw': 'var(--identity-location)',
          'event-raw': 'var(--identity-event)',
          'topic-raw': 'var(--identity-topic)',
          'story-raw': 'var(--identity-story)',
          'asset-raw': 'var(--identity-asset)',
        },
        /**
         * Entity-view feature tokens — derived per theme × mode by
         * deriveFeatureTokens() in config/theme-resolver.ts and registered in
         * config/theme-tokens.ts. Namespaced `ev` for the feature, deliberately
         * outside the `card` / `dt` namespaces.
         *
         * The two chips ship as ink + `-bg` pairs; always use them together —
         * the ink's AA guarantee is measured against its own tint.
         *
         * `ev-micro-muted` is the muted text tier for the micro type scale.
         * `text-text-tertiary` is NOT usable below `text-xs`: it fails AA over
         * the surface tier in 16 of 28 theme × mode combos (worst aurora light
         * 2.96:1), and micro sizes get no large-text exemption. Use
         * `text-ev-micro-muted` at micro-1 / micro-2 / micro-3 instead.
         *
         * Usage: ring-ev-selection, text-ev-graph-node-label,
         *        text-ev-accent-positive bg-ev-accent-positive-bg,
         *        text-micro-1 text-ev-micro-muted
         */
        ev: {
          selection: 'var(--ev-selection)',
          'graph-node-label': 'var(--ev-graph-node-label)',
          'graph-edge-label': 'var(--ev-graph-edge-label)',
          'marker-ground': 'var(--ev-marker-ground)',
          'pin-ring': 'var(--ev-pin-ring)',
          'flag-superseded': 'var(--ev-flag-superseded)',
          'flag-superseded-bg': 'var(--ev-flag-superseded-bg)',
          'accent-positive': 'var(--ev-accent-positive)',
          'accent-positive-bg': 'var(--ev-accent-positive-bg)',
          'micro-muted': 'var(--ev-micro-muted)',
          // The categorical ramp (map pin rings, timeline bars). Non-text, 3:1 on the
          // marker ground — never use one as a TEXT colour; labels stay `text-text`.
          'cat-1': 'var(--ev-cat-1)',
          'cat-2': 'var(--ev-cat-2)',
          'cat-3': 'var(--ev-cat-3)',
          'cat-4': 'var(--ev-cat-4)',
          'cat-5': 'var(--ev-cat-5)',
        },
        /**
         * Overlay tokens - for modal backdrops, media overlays, badges on images
         * These are intentionally NOT theme-dependent since overlays sit on top of
         * arbitrary content (images, videos) and need consistent contrast.
         */
        overlay: {
          backdrop: 'var(--overlay-backdrop)',
          heavy: 'var(--overlay-heavy)',
          medium: 'var(--overlay-medium)',
          light: 'var(--overlay-light)',
          text: 'var(--overlay-text)',
          border: 'var(--overlay-border)',
        },
        /**
         * Text on filled/primary backgrounds (buttons, active toggles)
         */
        'text-on-primary': 'var(--color-text-on-primary)',
        /**
         * Data Table tokens - use CSS variables for theme-aware table styling
         * These tokens automatically adapt to the current theme and mode.
         *
         * Usage:
         * - bg-dt-selected: Selected row background
         * - bg-dt-header: Table header background
         * - border-dt-subtle: Subtle border for rows
         * - text-dt-primary: Primary text color
         */
        dt: {
          selected: 'var(--dt-row-selected-bg)',
          'selected-hover': 'var(--dt-row-selected-hover-bg)',
          hover: 'var(--dt-row-hover-bg)',
          header: 'var(--dt-header-bg)',
          group: 'var(--dt-group-bg)',
          'group-hover': 'var(--dt-group-hover-bg)',
          'group-expanded': 'var(--dt-group-expanded-bg)',
          sort: 'var(--dt-sort-color)',
          focus: 'var(--dt-focus-ring)',
          'focus-offset': 'var(--dt-focus-ring-offset)',
          resize: 'var(--dt-resize-handle)',
          'resize-active': 'var(--dt-resize-handle-active)',
          'border-subtle': 'var(--dt-border-subtle)',
          'border-medium': 'var(--dt-border-medium)',
          'text-primary': 'var(--dt-text-primary)',
          'text-secondary': 'var(--dt-text-secondary)',
          'text-muted': 'var(--dt-text-muted)',
          'status-success-bg': 'var(--dt-status-success-bg)',
          'status-success-text': 'var(--dt-status-success-text)',
          'status-warning-bg': 'var(--dt-status-warning-bg)',
          'status-warning-text': 'var(--dt-status-warning-text)',
          'status-error-bg': 'var(--dt-status-error-bg)',
          'status-error-text': 'var(--dt-status-error-text)',
          'status-info-bg': 'var(--dt-status-info-bg)',
          'status-info-text': 'var(--dt-status-info-text)',
          'status-neutral-bg': 'var(--dt-status-neutral-bg)',
          'status-neutral-text': 'var(--dt-status-neutral-text)',
        },
        /**
         * Workflow Canvas tokens - dedicated token set for the workflow canvas subsystem.
         * These reference --wf-* CSS variables defined in index.css :root.
         *
         * Usage:
         * - bg-wf-node-bg: Node background
         * - border-wf-node-border: Node border
         * - text-wf-text-primary: Primary text in canvas
         * - bg-wf-canvas-bg: Canvas background
         * - border-wf-status-running: Running status border
         */
        wf: {
          'node-bg': 'var(--wf-node-bg)',
          'node-border': 'var(--wf-node-border)',
          'node-border-selected': 'var(--wf-node-border-selected)',
          'node-shadow': 'var(--wf-node-shadow)',
          'node-header-bg': 'var(--wf-node-header-bg)',
          'text-primary': 'var(--wf-text-primary)',
          'text-secondary': 'var(--wf-text-secondary)',
          'text-muted': 'var(--wf-text-muted)',
          'text-label': 'var(--wf-text-label)',
          'input-bg': 'var(--wf-input-bg)',
          'input-border': 'var(--wf-input-border)',
          'edge-color': 'var(--wf-edge-color)',
          'edge-selected': 'var(--wf-edge-selected)',
          'connection-line': 'var(--wf-connection-line)',
          'canvas-bg': 'var(--wf-canvas-bg)',
          'grid-color': 'var(--wf-grid-color)',
          'minimap-bg': 'var(--wf-minimap-bg)',
          'controls-bg': 'var(--wf-controls-bg)',
          'controls-border': 'var(--wf-controls-border)',
          'controls-icon': 'var(--wf-controls-icon)',
          'panel-bg': 'var(--wf-panel-bg)',
          'panel-border': 'var(--wf-panel-border)',
          'panel-hover': 'var(--wf-panel-hover)',
          divider: 'var(--wf-divider)',
          'handle-border': 'var(--wf-handle-border)',
          'status-idle': 'var(--wf-status-idle-border)',
          'status-running': 'var(--wf-status-running-border)',
          'status-success': 'var(--wf-status-success-border)',
          'status-error': 'var(--wf-status-error-border)',
          // Timed out / needs attention. `text-wf-status-warning` was already
          // used in seven places with no colour behind it, so it rendered in
          // the inherited text colour.
          'status-warning': 'var(--color-warning)',
        },
        /**
         * General-purpose status tokens - use these for status indicators outside of data tables
         * These reference the same CSS variables as data table status colors for consistency.
         *
         * Usage:
         * - bg-status-success-bg text-status-success-text: Success state
         * - bg-status-error-bg text-status-error-text: Error state
         * - bg-status-warning-bg text-status-warning-text: Warning state
         * - bg-status-info-bg text-status-info-text: Info state
         */
        status: {
          'success-bg': 'var(--dt-status-success-bg)',
          'success-text': 'var(--dt-status-success-text)',
          'warning-bg': 'var(--dt-status-warning-bg)',
          'warning-text': 'var(--dt-status-warning-text)',
          'error-bg': 'var(--dt-status-error-bg)',
          'error-text': 'var(--dt-status-error-text)',
          'info-bg': 'var(--dt-status-info-bg)',
          'info-text': 'var(--dt-status-info-text)',
          'neutral-bg': 'var(--dt-status-neutral-bg)',
          'neutral-text': 'var(--dt-status-neutral-text)',
        },
      },
      backgroundColor: {
        'surface-overlay': 'var(--surface-overlay-bg)',
        'white/8': 'rgba(255, 255, 255, 0.08)',
        'white/10': 'rgba(255, 255, 255, 0.1)',
        'white/12': 'rgba(255, 255, 255, 0.12)',
        'white/70': 'rgba(255, 255, 255, 0.7)',
        'white/90': 'rgba(255, 255, 255, 0.9)',
        'black/5': 'rgba(0, 0, 0, 0.05)',
        'black/8': 'rgba(0, 0, 0, 0.08)',
        'black/10': 'rgba(0, 0, 0, 0.1)',
      },
      borderColor: {
        'surface-overlay': 'var(--surface-overlay-border)',
        'white/15': 'rgba(255, 255, 255, 0.15)',
        'white/20': 'rgba(255, 255, 255, 0.2)',
        'black/5': 'rgba(0, 0, 0, 0.05)',
        'black/8': 'rgba(0, 0, 0, 0.08)',
        'black/10': 'rgba(0, 0, 0, 0.1)',
      },
      /**
       * Layering scale — see the `--z-*` block in index.css for what each tier
       * owns. Named so a floating panel states which layer it belongs to
       * instead of picking a number that the next panel has to outbid.
       */
      zIndex: {
        chrome: 'var(--z-chrome)',
        floating: 'var(--z-floating)',
      },
      boxShadow: {
        'glass-sm': 'var(--shadow-glass-sm)',
        'glass-md': 'var(--shadow-glass-md)',
        'glass-lg': 'var(--shadow-glass-lg)',
        'glass-xl': 'var(--shadow-glass-xl)',
      },
    },
  },
  plugins: [],
};

export default config;
