"""Keyword grammar — tokenizer + typed AST. User text NEVER reaches OpenSearch raw.

The old query path passed the user's string into a ``multi_match``, which is safe
but unexpressive. The temptation is ``query_string``, which accepts operators —
and also accepts ``*:*``, regex, and fielded lookups against fields the caller
was never authorized to read. So this module parses a small, closed Media Lake
grammar into a typed AST that the gateway compiles into bool clauses.

Precedence, as a RULE rather than an example:

    comma      binds LOOSEST  → alternatives (OR)
    whitespace binds tighter   → profile's implicit operator
    quotes     bind tightest   → a single phrase term

    woman singing, "live concert"   →   (woman AND singing) OR "live concert"

Everything optional is fail-closed: negation and parentheses are OFF unless the
profile permits them, and an explicit AND/OR is a literal term when the profile
disallows operators. Truncation at ``max_terms``/``max_or_groups`` ENUMERATES
what it dropped — a bare "truncated" flag leaves the user seeing fewer
groups than they typed with no visible cause.

This module is pure: no AWS imports, no I/O.

"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

__all__ = [
    "TermKind",
    "Term",
    "Group",
    "ParsedQuery",
    "parse",
]


class TermKind(StrEnum):
    WORD = "word"
    PHRASE = "phrase"


@dataclass(frozen=True)
class Term:
    """One leaf: a bare word or a quoted phrase, optionally negated."""

    text: str
    kind: TermKind = TermKind.WORD
    negated: bool = False

    def as_dict(self) -> dict:
        return {"text": self.text, "kind": self.kind.value, "negated": self.negated}

    @property
    def display(self) -> str:
        rendered = f'"{self.text}"' if self.kind is TermKind.PHRASE else self.text
        return f"NOT {rendered}" if self.negated else rendered


@dataclass(frozen=True)
class Group:
    """A conjunction (or profile-defined implicit operator) of terms.

    Groups are the OR alternatives produced by comma separation. A single-group
    query is the common case.
    """

    terms: tuple[Term, ...]
    operator: str = "and"

    def as_dict(self) -> dict:
        return {"operator": self.operator, "terms": [t.as_dict() for t in self.terms]}

    @property
    def display(self) -> str:
        joiner = f" {self.operator.upper()} "
        return joiner.join(t.display for t in self.terms)


@dataclass(frozen=True)
class ParsedQuery:
    """The typed AST plus a faithful account of what parsing did.

    ``dropped_terms`` / ``dropped_groups`` exist so the search plan can name the
    specific text that was discarded. ``display`` is the human-readable
    re-rendering the plan shows back to the user.
    """

    groups: tuple[Group, ...] = ()
    original_text: str = ""
    dropped_terms: tuple[str, ...] = ()
    dropped_groups: tuple[str, ...] = ()
    rejected_operators: tuple[str, ...] = ()
    unbalanced_quote: bool = False

    @property
    def is_empty(self) -> bool:
        return not self.groups

    @property
    def truncated(self) -> bool:
        return bool(self.dropped_terms or self.dropped_groups)

    @property
    def display(self) -> str:
        """Re-render the AST as the user-facing interpretation."""
        if not self.groups:
            return ""
        rendered = [g.display for g in self.groups]
        if len(rendered) == 1:
            return rendered[0]
        return " OR ".join(f"({r})" for r in rendered)

    def as_dict(self) -> dict:
        return {
            "display": self.display,
            "groups": [g.as_dict() for g in self.groups],
            "droppedTerms": list(self.dropped_terms),
            "droppedGroups": list(self.dropped_groups),
            "rejectedOperators": list(self.rejected_operators),
            "unbalancedQuote": self.unbalanced_quote,
        }


# ---------------------------------------------------------------------------
# Tokenizer
# ---------------------------------------------------------------------------

_OPERATOR_WORDS = {"and", "or"}
_NEGATION_PREFIXES = ("-", "!")


@dataclass
class _Scan:
    """Mutable scan state for one comma-delimited segment."""

    terms: list[Term] = field(default_factory=list)
    rejected: list[str] = field(default_factory=list)
    unbalanced: bool = False


def _split_top_level_commas(text: str) -> list[str]:
    """Split on commas that are OUTSIDE quotes.

    A comma inside a phrase is literal content: ``"Boston, MA"`` is one phrase,
    not two alternatives. Doing this before tokenizing is what makes comma
    binding loosest without a full parser.
    """
    segments: list[str] = []
    buffer: list[str] = []
    in_quotes = False
    for char in text:
        if char == '"':
            in_quotes = not in_quotes
            buffer.append(char)
        elif char == "," and not in_quotes:
            segments.append("".join(buffer))
            buffer = []
        else:
            buffer.append(char)
    segments.append("".join(buffer))
    return segments


def _tokenize_segment(
    segment: str, *, allow_quotes: bool, allow_negation: bool, allow_parentheses: bool = False
) -> _Scan:
    """Tokenize one comma-segment into terms."""
    scan = _Scan()
    index = 0
    length = len(segment)

    while index < length:
        char = segment[index]

        if char.isspace():
            index += 1
            continue

        if char == '"' and allow_quotes:
            close = segment.find('"', index + 1)
            if close == -1:
                # Unbalanced quote: treat the remainder as a phrase rather than
                # dropping the user's text, and record that we did.
                phrase = segment[index + 1 :].strip()
                scan.unbalanced = True
                if phrase:
                    scan.terms.append(Term(text=phrase, kind=TermKind.PHRASE))
                break
            phrase = segment[index + 1 : close].strip()
            if phrase:
                scan.terms.append(Term(text=phrase, kind=TermKind.PHRASE))
            index = close + 1
            continue

        # A bare word runs to the next space, or to the next quote when quoting
        # is enabled. When quoting is DISABLED a quote is an ordinary character,
        # so it must not terminate the scan — otherwise the scan makes no
        # progress and the tokenizer spins forever on a quoted input.
        end = index
        while end < length and not segment[end].isspace():
            if allow_quotes and segment[end] == '"':
                break
            end += 1
        if end == index:
            # Defensive: guarantee forward progress no matter what character we
            # are sitting on. A tokenizer that can stall is a latent hang.
            end = index + 1
        raw = segment[index:end]
        index = end

        negated = False
        word = raw
        if allow_negation and len(word) > 1 and word[0] in _NEGATION_PREFIXES:
            negated = True
            word = word[1:]
        elif not allow_negation and len(word) > 1 and word[0] in _NEGATION_PREFIXES:
            # Negation not permitted — strip the sigil and keep the word as a
            # literal so the user still gets results for what they typed.
            word = word[1:]

        # Parentheses are structural in every query language a user might try.
        # With grouping disabled they are noise, so strip them rather than
        # searching for a literal "(c)" and returning nothing.
        if not allow_parentheses:
            word = word.strip("()")
        # A stray quote left over from disabled quoting is never content.
        if not allow_quotes:
            word = word.replace('"', "")

        if not word:
            continue

        lowered = word.lower()
        if lowered in _OPERATOR_WORDS:
            # Handled by the caller via `allowed_operators`; a disallowed
            # operator becomes a literal term (and is reported).
            scan.terms.append(Term(text=word, kind=TermKind.WORD, negated=negated))
            scan.rejected.append(lowered)
            continue

        if lowered == "not" and allow_negation:
            # `NOT foo` — apply to the next token.
            scan.terms.append(Term(text="", kind=TermKind.WORD, negated=True))
            continue

        scan.terms.append(Term(text=word, kind=TermKind.WORD, negated=negated))

    # Resolve any dangling `NOT` markers onto the following term.
    resolved: list[Term] = []
    pending_negation = False
    for term in scan.terms:
        if term.text == "" and term.negated:
            pending_negation = True
            continue
        if pending_negation:
            resolved.append(Term(text=term.text, kind=term.kind, negated=True))
            pending_negation = False
        else:
            resolved.append(term)
    scan.terms = resolved
    return scan


def parse(
    text: str,
    *,
    implicit_operator: str = "and",
    allow_quoted_phrases: bool = True,
    allow_explicit_operators: bool = True,
    allowed_explicit_operators: tuple[str, ...] = ("and", "or"),
    allow_negation: bool = False,
    allow_parentheses: bool = False,
    max_terms: int = 20,
    max_or_groups: int = 8,
) -> ParsedQuery:
    """Parse user text into a typed AST under a profile's syntax policy.

    Never raises on user input: malformed text degrades to the best faithful
    interpretation and records what happened, because a 400 on a stray quote is a
    worse experience than a slightly-reinterpreted query.
    """
    original = text or ""
    stripped = original.strip()
    if not stripped:
        return ParsedQuery(original_text=original)

    segments = _split_top_level_commas(stripped)

    groups: list[Group] = []
    dropped_terms: list[str] = []
    dropped_groups: list[str] = []
    rejected: list[str] = []
    unbalanced = False
    total_terms = 0

    for segment in segments:
        if not segment.strip():
            continue

        # Group budget: enumerate the dropped groups rather than reporting a
        # bare boolean.
        if len(groups) >= max_or_groups:
            dropped_groups.append(segment.strip())
            continue

        scan = _tokenize_segment(
            segment,
            allow_quotes=allow_quoted_phrases,
            allow_negation=allow_negation,
            allow_parentheses=allow_parentheses,
        )
        unbalanced = unbalanced or scan.unbalanced

        # An explicit operator the profile forbids is reported, and the word
        # stays a literal term.
        for op in scan.rejected:
            if not allow_explicit_operators or op not in allowed_explicit_operators:
                rejected.append(op)

        # Drop operator words that the profile DOES permit — they are structural,
        # not searchable content. `a AND b` means the implicit operator already
        # applied; `a OR b` inside one segment is approximated by the segment's
        # operator, since only comma creates a true alternative.
        kept: list[Term] = []
        segment_operator = implicit_operator
        for term in scan.terms:
            lowered = term.text.lower()
            if (
                allow_explicit_operators
                and lowered in _OPERATOR_WORDS
                and lowered in allowed_explicit_operators
            ):
                if lowered == "or":
                    segment_operator = "or"
                continue
            if total_terms >= max_terms:
                # `term.display`, not `term.text`: the raw text holds a phrase WITHOUT
                # its quotes, so a dropped `"live concert"` was reported as
                # `live concert` — which reads as two dropped words rather than one
                # dropped phrase, and misstates what the truncation actually removed.
                # `display` also carries the `NOT` for a negated term.
                dropped_terms.append(term.display)
                continue
            kept.append(term)
            total_terms += 1

        if kept:
            groups.append(Group(terms=tuple(kept), operator=segment_operator))

    return ParsedQuery(
        groups=tuple(groups),
        original_text=original,
        dropped_terms=tuple(dropped_terms),
        dropped_groups=tuple(dropped_groups),
        rejected_operators=tuple(dict.fromkeys(rejected)),
        unbalanced_quote=unbalanced,
    )
