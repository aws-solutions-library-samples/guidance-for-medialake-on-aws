"""Apply an endpoint's mapping to a request body.

The body is untrusted. The mapping is the only way any of it reaches a run: named
fields go to ``params``, a subject expression yields asset ids, a location expression
yields ``params.source_location``. Everything else stays in the S3 copy of the body.

Limits are enforced on the OUTPUT, because that is what rides the EventBridge event
(256 KB) and the trigger envelope.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

import jmespath
from jmespath.exceptions import JMESPathError

from .models import EndpointMapping

__all__ = ["MAX_MAPPED_BYTES", "MappingError", "MappingResult", "apply_mapping", "compile_mapping"]

#: Mapped output budget — well under the 256 KB event cap, leaving room for the rest.
MAX_MAPPED_BYTES = 64 * 1024
MAX_SUBJECTS = 100
_ASSET_ID = re.compile(r"^[A-Za-z0-9_\-:.]{1,128}$")
_MAX_LOCATION_CHARS = 2048


class MappingError(ValueError):
    """The mapping cannot be applied to this body. ``code`` goes to the delivery log."""

    def __init__(self, code: str, message: str = "") -> None:
        self.code = code
        super().__init__(message or code)


@dataclass(frozen=True)
class MappingResult:
    params: dict[str, Any] = field(default_factory=dict)
    subject_asset_ids: list[str] = field(default_factory=list)


def compile_mapping(mapping: EndpointMapping) -> None:
    """Raise ``MappingError(mapping_invalid)`` if any expression does not compile.

    Called when a mapping is saved so a broken expression is refused at the API, not
    discovered on the first delivery.
    """
    expressions = [*mapping.params.values(), mapping.subject, mapping.location]
    for expression in expressions:
        if expression is None:
            continue
        try:
            jmespath.compile(expression)
        except JMESPathError as exc:
            raise MappingError("mapping_invalid", f"{expression!r}: {exc}") from exc


def _search(expression: str, document: Any) -> Any:
    try:
        return jmespath.search(expression, document)
    except JMESPathError as exc:
        raise MappingError("mapping_failed", str(exc)) from exc


def apply_mapping(mapping: EndpointMapping, body: bytes, content_type: str) -> MappingResult:
    """Evaluate the mapping. An empty mapping on any body yields an empty result.

    Raises:
        MappingError: the body must be JSON for a non-empty mapping and is not
            (``body_not_json``); an expression fails; a subject is not an id
            (``subject_invalid``); the output is over budget (``mapping_too_large``).
    """
    if not mapping.params and not mapping.subject and not mapping.location:
        return MappingResult()

    if "json" not in (content_type or "").lower():
        raise MappingError("body_not_json", "a field mapping needs a JSON body")
    try:
        document = json.loads(body)
    except (ValueError, UnicodeDecodeError) as exc:
        raise MappingError("body_not_json", "request body is not valid JSON") from exc

    params: dict[str, Any] = {}
    for name, expression in mapping.params.items():
        value = _search(expression, document)
        if value is not None:
            params[name] = value

    if mapping.location:
        location = _search(mapping.location, document)
        if location is not None:
            if not isinstance(location, str) or len(location) > _MAX_LOCATION_CHARS:
                raise MappingError("location_invalid", "location must be a string URL or URI")
            params["source_location"] = location

    subjects: list[str] = []
    if mapping.subject:
        raw = _search(mapping.subject, document)
        values = raw if isinstance(raw, list) else ([] if raw is None else [raw])
        for value in values:
            if not isinstance(value, str) or not _ASSET_ID.match(value):
                # A subject is a REFERENCE; a URL or object here is a mapping mistake,
                # refused rather than smuggled onto the subject (trigger-output/3 rule 1).
                raise MappingError("subject_invalid", "subject mapping must yield asset ids")
            subjects.append(value)
        if len(subjects) > MAX_SUBJECTS:
            raise MappingError("subject_invalid", f"more than {MAX_SUBJECTS} subjects")

    if len(json.dumps(params, default=str).encode()) > MAX_MAPPED_BYTES:
        raise MappingError("mapping_too_large", f"mapped fields exceed {MAX_MAPPED_BYTES} bytes")
    return MappingResult(params=params, subject_asset_ids=subjects)
