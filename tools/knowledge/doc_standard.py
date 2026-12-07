"""The documentation standard's checks (``openwiki/SCHEMA.md``), as pure functions.

``audit_okf_quality.py`` runs :func:`check_page` over every page whose ``type`` is one of the
standard's page types. A page in the single-page layout (``Domain Service``) is not checked
until its domain is migrated.
"""

from __future__ import annotations

import re

#: Page types the standard applies to.
STANDARD_TYPES = ("Domain Overview", "Domain Topic", "Domain Reference")

#: ``overview.md`` sections, in order. Every one is required.
OVERVIEW_SECTIONS = (
    "Purpose",
    "Responsibilities",
    "Key concepts",
    "Architecture",
    "Data model",
    "Interfaces",
    "Configuration",
    "Dependencies",
    "Security and tenancy",
    "Limits",
    "Operations",
    "Related",
)

#: Topic page sections, in order. Each is optional; those present keep this order.
TOPIC_SECTIONS = (
    "Overview",
    "Rules and behaviour",
    "States and transitions",
    "Interfaces",
    "Errors",
    "Limits",
    "Related",
)

#: Overview sections that must contain a Mermaid diagram of the named kind.
OVERVIEW_DIAGRAMS = {"Architecture": "flowchart"}

#: Words that describe history rather than current behaviour.
_HISTORY = re.compile(
    r"\b(?:changes since|previously|no longer|used to|was replaced|has been replaced|"
    r"is now|are now|now (?:reads|writes|uses|returns|takes|carries|answers)|"
    r"superseded \d{4}|fixed in|formerly)\b",
    re.I,
)
#: Dates written into prose (ISO dates outside code spans).
_DATE = re.compile(r"\b20\d\d-[01]\d-[0-3]\d\b")
#: Internal planning identifiers: requirements, stories, acceptance criteria, findings,
#: plan and design references and section numbers of other documents. Product identifiers
#: (error codes such as ``SCHEMA-017``) are written in code spans, which are not checked.
_INTERNAL_ID = re.compile(
    r"\b(?:FR|NFR|AD|AC|PB|RV|ENT|QA|CTR|AST|DEH)-\d+\b|\bStory \d+\.\d+\b|\bEpic \d+\b|"
    r"\bAC ?#\d+\b|\bF-\d+\b|\bR\d+\.\d+\b|§ ?\d+|\b(?:plan|design|spec) (?:§|D\d|section)|"
    r"\bD\d{1,2}\b(?=[,.;)\s])"
)
#: Links from a domain page to the bundle's records and reviews, which the standard keeps out
#: of domain pages. ``../reviews/`` is the Reviews domain and is allowed.
_INTERNAL_LINK = re.compile(r"\]\((?:\.\./\.\./|/)(?:records|reviews)/")
#: Attribution the standard removes from the page header.
_ATTRIBUTION_KEYS = ("generated", "verified")


def _strip_code(text: str) -> str:
    """Remove fenced blocks, inline code spans and generated regions, which are exempt."""
    text = re.sub(r"<!-- generated:([a-z-]+)(?::[a-z0-9-]+)?:begin -->.*?<!-- generated:\1(?::[a-z0-9-]+)?:end -->", "", text, flags=re.S)
    text = re.sub(r"```.*?```", "", text, flags=re.S)
    text = re.sub(r"`[^`\n]*`", "", text)
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    return text


def sections(body: str) -> list[str]:
    """Level-2 headings in order."""
    return re.findall(r"^## (.+?)\s*$", body, re.M)


def section_text(body: str, title: str) -> str:
    """The body of one level-2 section, or '' when absent."""
    m = re.search(rf"^## {re.escape(title)}\s*$(.*?)(?=^## |\Z)", body, re.M | re.S)
    return m.group(1) if m else ""


def _diagram_kinds(text: str) -> list[str]:
    return [m.split()[0] for m in re.findall(r"```mermaid\n(.*?)\n", text)]


def check_page(rel: str, fm: dict, body: str) -> list[str]:
    """Every way the page breaks the standard, as ``"<rel>: <problem>"`` strings."""
    page_type = fm.get("type")
    if page_type not in STANDARD_TYPES:
        return []
    errors = [f"{rel}: frontmatter `{k}` is not used under the standard" for k in _ATTRIBUTION_KEYS if k in fm]
    if page_type != "Domain Reference" and not fm.get("sources"):
        errors.append(f"{rel}: `sources` is required")

    found = sections(body)
    if page_type == "Domain Overview":
        if not rel.endswith("/overview.md"):
            errors.append(f"{rel}: a Domain Overview must be named overview.md")
        missing = [s for s in OVERVIEW_SECTIONS if s not in found]
        if missing:
            errors.append(f"{rel}: missing sections: {', '.join(missing)}")
        order = [s for s in found if s in OVERVIEW_SECTIONS]
        if order != [s for s in OVERVIEW_SECTIONS if s in order]:
            errors.append(f"{rel}: sections out of order: {', '.join(order)}")
        for title, kind in OVERVIEW_DIAGRAMS.items():
            if kind not in _diagram_kinds(section_text(body, title)):
                errors.append(f"{rel}: section {title} needs a `{kind}` diagram")
    elif page_type == "Domain Topic":
        order = [s for s in found if s in TOPIC_SECTIONS]
        if order != [s for s in TOPIC_SECTIONS if s in order]:
            errors.append(f"{rel}: sections out of order: {', '.join(order)}")
        if "States and transitions" in found and "stateDiagram-v2" not in _diagram_kinds(
            section_text(body, "States and transitions")
        ):
            errors.append(f"{rel}: section States and transitions needs a `stateDiagram-v2` diagram")

    for kind_line in re.finditer(r"```mermaid\n.*?```\n", body, re.S):
        after = body[kind_line.end():].lstrip("\n").split("\n", 1)[0]
        if not after.strip() or after.startswith(("#", "|", "```", "-", "<!--")):
            errors.append(f"{rel}: a diagram must be followed by a sentence that states what it shows")

    prose = _strip_code(body)
    for pattern, label in (
        (_HISTORY, "describes history"),
        (_DATE, "has a date in prose"),
        (_INTERNAL_ID, "has an internal identifier"),
        (_INTERNAL_LINK, "links to a record or review"),
    ):
        for m in pattern.finditer(prose):
            line = prose[: m.start()].count("\n") + 1
            errors.append(f"{rel}: {label}: {m.group(0)!r} (prose line {line})")
    return errors
