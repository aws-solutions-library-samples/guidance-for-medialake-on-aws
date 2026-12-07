# Domain Docs

How the engineering skills should consume this repo's domain documentation when exploring the codebase.

Media Lake keeps one documentation home, `openwiki/` (`knowledge.sh check` fails on Markdown
anywhere else). The glossary and decision records therefore live there, not at the repo root
or under `docs/`.

## Before exploring, read these

- **`openwiki/GLOSSARY.md`**: the project's vocabulary (single-context; there is no `GLOSSARY-MAP.md`).
- **Decision records**, when the project keeps them: read the ones that touch the area you're about to work in, and copy an existing record's header when adding one. Skip this when there are none.
- For how the system behaves **now**, the domain and platform concepts (`openwiki/domains/`, `openwiki/concepts/`) win over any record; records explain intent and history.

If the glossary doesn't exist yet, **proceed silently**. Don't flag its absence; don't suggest creating it upfront. The `/domain-modeling` skill (reached via `/grill-with-docs` and `/improve-codebase-architecture`) creates it lazily when terms or decisions actually get resolved.

## File structure

```
/
├── openwiki/
│   ├── GLOSSARY.md
│   └── records/
│       ├── decisions/                 ← ADRs (system-wide; one context)
│       │   ├── 2026-09-30-inbound-webhooks.md
│       │   └── 2026-11-16-asset-versions.md
│       └── specs/<feature-id>/        ← /to-spec output (requirements, design, tasks)
├── backend/ frontend/ infra/ layers/
```

## Use the glossary's vocabulary

When your output names a domain concept (in an issue title, a refactor proposal, a hypothesis, a test name), use the term as defined in `openwiki/GLOSSARY.md`. Don't drift to synonyms the glossary explicitly avoids.

If the concept you need isn't in the glossary yet, that's a signal: either you're inventing language the project doesn't use (reconsider) or there's a real gap (note it for `/domain-modeling`).

## Flag ADR conflicts

If your output contradicts an existing ADR, surface it explicitly rather than silently overriding:

> _Contradicts `2026-11-16-asset-versions.md` (never delete S3 versions), but worth reopening because…_
