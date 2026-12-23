"""Validation of collection metadata against a type's Schema block — pure Python.

Schema owns the block and compiles it (design: Types). This module asks a
:class:`~domain.ports.BlockSchemaSource` for the compiled JSON Schema of the newest live block major and
checks ``metadata`` locally with a Draft 2020-12 validator. A type without a block takes no
metadata at all (R-T5: no free-form keys outside the block).

The compiled validator is cached for :data:`VALIDATOR_TTL_SECONDS` keyed by the schema's content
hash, so a hot collection costs no schema build. Which hash a ``(namespace, major)`` currently
answers is the source's concern (the Schema client holds that for 60 seconds too).
"""

from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

from domain.errors import CollectionValidationError
from domain.models import CollectionType
from domain.ports import BlockSchema, BlockSchemaSource
from jsonschema import Draft202012Validator

#: How long a built validator is reused.
VALIDATOR_TTL_SECONDS = 60.0
#: Validators kept at once.
MAX_CACHED_VALIDATORS = 64
#: Errors returned to the caller. More are counted and dropped.
MAX_REPORTED_ERRORS = 20


class MetadataValidator:
    """Checks metadata against the newest live major of the type's block."""

    def __init__(
        self,
        source: BlockSchemaSource,
        *,
        ttl_seconds: float = VALIDATOR_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._source = source
        self._ttl = ttl_seconds
        self._clock = clock
        # content hash -> (expires_at, validator)
        self._validators: OrderedDict[str, tuple[float, Draft202012Validator]] = OrderedDict()

    def check_block(self, tenant_id: str, namespace: str) -> None:
        """Raise ``TYPE_BLOCK_INVALID`` unless ``namespace`` is a collection block that resolves."""
        self._source.block_schema(tenant_id, namespace)

    def block_schema(self, tenant_id: str, namespace: str) -> BlockSchema:
        """The compiled schema of ``namespace``, for a client that renders a form from it."""
        return self._source.block_schema(tenant_id, namespace)

    def _validator(self, tenant_id: str, namespace: str) -> tuple[Draft202012Validator, int, str]:
        schema = self._source.block_schema(tenant_id, namespace)
        major = schema.major
        now = self._clock()
        cached = self._validators.get(schema.content_hash) if schema.content_hash else None
        if cached is not None and cached[0] > now:
            return cached[1], major, schema.version
        try:
            Draft202012Validator.check_schema(schema.schema)
        except Exception as error:  # noqa: BLE001 - a bad compiled schema is Schema's fault, not the caller's
            raise CollectionValidationError(
                f"The compiled schema of {namespace}@{major} is not a valid JSON Schema",
                error_code="TYPE_BLOCK_INVALID",
                field="block",
            ) from error
        validator = Draft202012Validator(schema.schema)
        if schema.content_hash:
            self._validators[schema.content_hash] = (now + self._ttl, validator)
            self._validators.move_to_end(schema.content_hash)
            while len(self._validators) > MAX_CACHED_VALIDATORS:
                self._validators.popitem(last=False)
        return validator, major, schema.version

    def validate(
        self,
        tenant_id: str,
        collection_type: CollectionType,
        metadata: dict[str, Any],
    ) -> str | None:
        """Raise ``METADATA_VALIDATION_FAILED`` (400) when ``metadata`` does not satisfy the block.

        Checked against the newest live major of the type's block, whichever that is now.
        Returns the full ``MAJOR.MINOR.PATCH`` of the artifact it was checked against (stored as
        ``block_version``), or ``None`` for a type with no block.
        """
        block = collection_type.block
        if block is None:
            if metadata:
                raise CollectionValidationError(
                    f"Type {collection_type.type_id!r} has no schema block, so it takes no metadata",
                    error_code="METADATA_VALIDATION_FAILED",
                    field="metadata",
                )
            return None
        validator, major, version = self._validator(tenant_id, block.namespace)
        errors = sorted(validator.iter_errors(metadata), key=lambda e: list(map(str, e.path)))
        if not errors:
            return version or None
        reported = [
            {"path": "/".join(str(part) for part in error.absolute_path), "message": error.message}
            for error in errors[:MAX_REPORTED_ERRORS]
        ]
        raise CollectionValidationError(
            f"metadata does not match {block.namespace}@{major}: {reported[0]['message']}",
            error_code="METADATA_VALIDATION_FAILED",
            field="metadata",
            details={"errors": reported, "errorCount": len(errors)},
        )
