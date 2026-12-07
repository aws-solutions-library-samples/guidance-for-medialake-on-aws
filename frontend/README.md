# Media Lake — Frontend

The Media Lake frontend is a React single-page application for managing media assets, collections, workflows, and metadata across multi-tenant environments.

## Tech Stack

| Category | Technology |
|----------|-----------|
| Framework | React 19 + TypeScript |
| Build | Vite 7 |
| UI Components | React Aria Components (accessible primitives) |
| Styling | Tailwind CSS 4 with custom design-system tokens |
| Routing | TanStack Router (file-based) |
| Server State | TanStack React Query v5 |
| Client State | Zustand |
| Icons | lucide-react |
| Toasts | sonner |
| i18n | i18next (EN + FR) |
| Testing | Vitest + React Testing Library + fast-check |

## Prerequisites

- Node.js 24 (see `.nvmrc`)
- pnpm

## Quick Start

```bash
pnpm install          # Install dependencies
pnpm dev              # Start dev server
pnpm build            # Production build
pnpm test -- --run    # Run tests once
pnpm lint:fix         # Fix lint issues
```

## Project Structure

```
src/
├── features/           # Feature modules (primary code organization)
│   ├── dashboard/      # Dashboard with grid widgets
│   ├── workflow-canvas/ # Node-based workflow editor (XYFlow)
│   ├── search/         # Search functionality
│   ├── collections/    # Collection management
│   ├── connectors/     # Storage connector management
│   ├── config/         # Tenant configuration
│   ├── me/             # User profile and security
│   ├── entities/       # Entity management
│   ├── notifications/  # Toast and notification utilities
│   ├── users/          # User admin (CRUD, enable/disable)
│   └── layout/         # App layout management
├── shared/             # Cross-feature shared code
│   ├── api/            # Base API client, createResourceHooks factory
│   ├── components/     # Reusable components (ui/primitives, modals, media)
│   └── types/          # Shared TypeScript types
├── routes/             # TanStack Router file-based routes
├── stores/             # Global Zustand stores
├── contexts/           # React contexts (ThemeContext)
├── config/             # Design-system barrel, themes, tokens, surface utility
├── i18n/               # Internationalization (EN + FR locale files)
├── authorization/      # CASL-based permission system
├── hooks/              # Global custom hooks
├── lib/                # Third-party configs (queryClient)
├── utils/              # Utility functions (logger, performance)
└── types/              # Global TypeScript types
```

## Themes

Six themes are available, each supporting **light/dark mode** and **glass/solid visual mode**:

| Theme | Description |
|-------|------------|
| `aurora` | Northern lights with gradient orbs (default) |
| `neon` | Cyberpunk with electric accents |
| `minimal` | Clean, understated design |
| `waves` | Ocean-inspired flowing elements |
| `silk` | Elegant ribbon animations |
| `clouds` | Soft, atmospheric drifting clouds |

Theme selection is managed via `useTheme()` from `ThemeContext`. All styling flows through CSS variables — components never branch on visual mode directly.

## Design System

All UI components are sourced from RAC-based primitives in `@/shared/components/ui/primitives`, re-exported through `@/config/design-system`. Use `surfaceClasses()` from `@/config/surface` for consistent surface styling.

Key tokens:
- **Semantic colors**: `bg-primary`, `text-text`, `border-border`, `bg-surface`, `bg-danger`, `text-warning`, `text-success`
- **Surface tokens**: `bg-surface-bg`, `border-surface-border`, `bg-surface-elevated-bg`
- **Overlay tokens**: `bg-overlay-backdrop`, `bg-overlay-heavy`, `text-overlay-text`
- Always include `dark:` variants when using mode-specific classes

## Internationalization

- All user-facing strings must use `t()` via `useI18n` from `@/i18n`
- ESLint enforces `i18next/no-literal-string` as an error
- Keys use `SCREAMING_SNAKE_CASE` in nested JSON: `SECTION.KEY`
- Locale files: `src/i18n/locales/{en,fr}/{namespace}.json`
- Always add both EN and FR translations simultaneously

## Code Quality

- **No `console.log`** — use `logger` from `@/utils/logger`
- **No raw `fetch`** — use the unified API client from `@/shared/api`
- **No hardcoded colors** — use semantic tokens
- ESLint + Prettier + TypeScript strict mode
- Pre-commit hooks enforce all rules

## Testing

```bash
pnpm test              # Watch mode
pnpm test -- --run     # Single run
pnpm test:coverage     # With coverage
pnpm test:ui           # Vitest UI
```

- **Vitest** for unit/integration tests
- **React Testing Library** for component tests
- **fast-check** for property-based tests
