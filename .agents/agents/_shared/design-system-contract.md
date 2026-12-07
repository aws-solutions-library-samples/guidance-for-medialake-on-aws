# Design-System Fidelity Contract

Every prototype and every UI review is judged against THIS. A prototype that
looks nice but violates the contract is a failure — it will not survive port
into the real app. "Matches my system" means: built from the real primitives,
themed by the real tokens, and it renders correctly in a real browser across
themes and modes.

Canonical source of truth (read these, do not guess):
- `frontend/src/config/design-system.ts` — the component barrel (what you may import)
- `frontend/src/config/surface.ts` — `surfaceClasses()` and its variants
- `frontend/src/config/themes.ts`, `theme-presets.ts`, `tokens.ts` — themes + tokens
- `AGENTS.md` "Frontend" critical rules — the enforced law
- Skills: `react-aria`, `frontend-design`, `web-design-guidelines`

## Non-negotiable rules (each is an automatic reject if violated)

1. **Components come from the barrel.** Import UI from `@/config/design-system`
   or `@/shared/components/ui/primitives`. NEVER import `@heroui/*` or
   `react-aria-components` directly. Available: `Button`, `Surface` (alias
   `Card`), `Dialog` (alias `Modal`/`Drawer`), `Menu`/`MenuItem`, `Select`,
   `Tabs`/`TabList`/`Tab`/`TabPanel`, `Switch`, `Checkbox`, `Radio`, `Slider`,
   `Accordion`, `Input`/`TextArea`/`TextField`, `Form`, `ToggleButton`,
   `Toolbar`, `Meter`, `ProgressBar`, `Pagination`, `Toaster`/`toast`, `Badge`,
   `Chip`, `Avatar`, `Spinner`, `Skeleton`, `Separator`, `Kbd`, `Label`,
   `Header`. If a needed component is not in the barrel, compose from these —
   do not reach for a third-party lib.

2. **Glass surfaces come from `surfaceClasses()`**, never hand-rolled.
   `import { surfaceClasses } from '@/config/surface'`. Variants:
   `card`, `raised`, `panel`, `modal`, `tooltip`, `dropdown`, `input`.
   Example: `<div className={surfaceClasses('card', { hover: true })}>`.
   NEVER write raw `backdrop-blur-*` classes; the glass/solid look is driven by
   CSS variables (`--surface-bg`, `--surface-border`, `--surface-elevated-bg`,
   `--input-bg`, …) set on `:root` by ThemeContext. Use `raised`/`input` (flat,
   non-glass tiers) when nesting inside a glass `card`/`panel`/`modal` to avoid
   muddy glass-on-glass.

3. **Semantic color tokens only.** `text-text`, `bg-surface`, `border-border`,
   `bg-primary`, `text-danger`, etc. NEVER hardcoded palette values
   (`#0ea5e9`, `bg-blue-500`, `rgb(...)`) and never legacy HeroUI tokens. If a
   color is needed that no token names, that is a token gap to flag — not a
   hardcode.

4. **i18n is mandatory.** All user-facing strings go through `t()` via
   `useI18n` from `@/i18n`. No literal JSX text (ESLint `i18next/no-literal-string`
   is an error). For a prototype, add keys to `frontend/src/i18n/locales/en/`
   AND `fr/` (both, or the key-sync hook fails). Use `<Trans>` for interpolation.

5. **No `console.log`** — use `logger` from `@/utils/logger`.
   **No raw `fetch`** — use `api` from `@/shared/api` (and `createResourceHooks`);
   API paths have **no leading slash** (`api.get('assets/123')`).

6. **GPU-only animations** — `transform`, `opacity`, `filter`. Never animate
   layout properties. React Compiler is on — do not scatter `useMemo`/
   `useCallback`/`React.memo` unless profiling proves a need.

## The prototype sandbox

Prototypes live in `frontend/src/routes/__prototype/` (TanStack file-based
route; dev-only, never shipped). Each prototype is a real `.tsx` that imports
the real primitives, real `surfaceClasses`, real tokens, wrapped in the real
`ThemeProvider`. That is what makes it a faithful preview instead of a mock.

## The browser-validate loop (fast, every prototype)

1. Prototyper writes the component + a `__prototype/<name>.tsx` route.
2. User has the dev server running (`cd frontend && pnpm dev`) — the agent must
   NOT start long-running servers itself; ask the user to start it once.
3. Drive it in a real browser via the `playwright-plus` MCP (or the
   `medialake-qa` skill): navigate to the prototype route, then for EACH of at
   least three theme/mode combos (e.g. a light glass, a dark glass, a solid
   mode) — screenshot, and snapshot the a11y tree.
4. Verify state (not screenshots alone): focus order, roles/names, keyboard
   operability, `prefers-reduced-motion`, and that surfaces actually render
   translucent in glass and opaque in solid.
5. Hand screenshots + a11y snapshots + the source to the council.

## What "matches my system" is scored on

- **Fidelity** — real barrel components + `surfaceClasses` + semantic tokens;
  zero hardcoded colors, zero raw `backdrop-blur`, zero direct RAC/HeroUI imports.
- **Theming** — renders correctly across the 6 themes × light/dark × glass/solid
  (spot-check ≥3 combos); no combo is broken or unreadable.
- **Accessibility floor** — keyboard-operable, correct roles/names, visible
  focus, contrast holds in every checked mode (`web-design-guidelines`).
- **i18n** — no literal strings; EN + FR keys present.
- **Behavior** — states (loading/empty/error/populated) are all designed, not
  just the happy path.
