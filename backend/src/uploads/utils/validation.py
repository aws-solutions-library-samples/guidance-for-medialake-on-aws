"""Validation utilities for upload handlers."""

from config import (
    ASSET_ALLOWED_TYPE_PREFIXES,
    EXTENSION_CONTENT_TYPES,
    GENERIC_CONTENT_TYPES,
    MAX_ASSET_SIZE,
    MAX_FILE_NAME_LENGTH,
)


def _format_size(num_bytes: int) -> str:
    """Human-readable size for error messages (GB for big caps, MB/KB for small)."""
    for unit, factor in (("GB", 1024**3), ("MB", 1024**2), ("KB", 1024)):
        if num_bytes >= factor:
            value = num_bytes / factor
            return f"{value:g}{unit}"
    return f"{num_bytes} bytes"


class ValidationError(Exception):
    """Raised when file validation fails.

    Attributes:
        message: Human-readable error message
        code: Machine-readable error code
    """

    def __init__(self, message: str, code: str = "VALIDATION_ERROR") -> None:
        self.message = message
        self.code = code
        super().__init__(message)


def validate_asset_upload(file_name: str | None, file_type: str | None, file_size: int) -> None:
    """Validate file metadata for asset upload.

    Args:
        file_name: Original file name
        file_type: MIME type of the file
        file_size: Size of the file in bytes

    Raises:
        ValidationError: If validation fails

    - Validate file name length (max 255)
    - Validate file size (1 byte to MAX_ASSET_SIZE, 5 TiB)
    - Validate file type (image/*, audio/*, video/*)
    """
    # Validate file name
    if not file_name:
        raise ValidationError("File name is required", "INVALID_FILE_NAME")

    if len(file_name) > MAX_FILE_NAME_LENGTH:
        raise ValidationError(
            f"File name exceeds maximum length of {MAX_FILE_NAME_LENGTH} characters",
            "INVALID_FILE_NAME",
        )

    # Validate file size
    if file_size <= 0:
        raise ValidationError("File size must be greater than 0", "INVALID_FILE_SIZE")

    if file_size > MAX_ASSET_SIZE:
        # Render in the largest sensible unit: "5120.0GB" is not a useful message.
        if MAX_ASSET_SIZE >= 1024**4:
            max_size_str = f"{MAX_ASSET_SIZE / 1024**4:g}TiB"
        else:
            max_size_str = f"{MAX_ASSET_SIZE / 1024**3:g}GiB"
        raise ValidationError(
            f"File size exceeds maximum of {max_size_str}",
            "INVALID_FILE_SIZE",
        )

    # Validate file type
    if not file_type:
        raise ValidationError("File type is required", "INVALID_FILE_TYPE")

    effective_type = resolve_content_type(file_name, file_type)

    is_allowed = any(effective_type.startswith(prefix) for prefix in ASSET_ALLOWED_TYPE_PREFIXES)
    if not is_allowed:
        raise ValidationError(
            f"File type {effective_type} not allowed. Allowed types: image/*, audio/*, video/*",
            "INVALID_FILE_TYPE",
        )


def validate_upload(
    file_name: str | None,
    file_type: str | None,
    file_size: int,
    *,
    allowed_type_prefixes: tuple[str, ...] | list[str],
    max_size: int,
) -> None:
    """Validate file metadata for an arbitrary upload context.

    Generalizes :func:`validate_asset_upload`: same filename + size rules, but the
    allowed MIME prefixes and the size ceiling come from the context spec. An
    EMPTY ``allowed_type_prefixes`` skips the MIME allow-list entirely (used by the
    scratch context, which accepts any type) while STILL enforcing filename and
    size — so an ephemeral upload is bounded even though it is not type-restricted.

    Args:
        file_name: Original file name.
        file_type: MIME type reported by the client.
        file_size: Size in bytes.
        allowed_type_prefixes: MIME prefixes to accept; empty = accept any type.
        max_size: Maximum allowed size in bytes.

    Raises:
        ValidationError: If validation fails.
    """
    if not file_name:
        raise ValidationError("File name is required", "INVALID_FILE_NAME")

    if len(file_name) > MAX_FILE_NAME_LENGTH:
        raise ValidationError(
            f"File name exceeds maximum length of {MAX_FILE_NAME_LENGTH} characters",
            "INVALID_FILE_NAME",
        )

    if file_size <= 0:
        raise ValidationError("File size must be greater than 0", "INVALID_FILE_SIZE")

    if file_size > max_size:
        raise ValidationError(
            f"File size exceeds maximum of {_format_size(max_size)}",
            "INVALID_FILE_SIZE",
        )

    if not file_type:
        raise ValidationError("File type is required", "INVALID_FILE_TYPE")

    # Empty allow-list => any type accepted (scratch). Skip the MIME allow-list but
    # keep requiring a non-empty declared type so the presign still signs one.
    if not allowed_type_prefixes:
        return

    effective_type = resolve_content_type(file_name, file_type)
    is_allowed = any(effective_type.startswith(prefix) for prefix in allowed_type_prefixes)
    if not is_allowed:
        raise ValidationError(
            f"File type {effective_type} not allowed",
            "INVALID_FILE_TYPE",
        )


def resolve_content_type(file_name: str | None, file_type: str | None) -> str:
    """Resolve the effective content type for a file.

    Browsers leave ``File.type`` empty for professional media formats (EXR, DPX,
    Radiance HDR, TGA, camera RAW, ...), and some clients send octet-stream for
    everything. In those cases the filename extension is the only signal available,
    so it is consulted rather than rejecting a file the pipeline can process.

    A caller-supplied specific type always wins — this only fills in blanks.

    Note: this is for the *allow-list decision* only. The presigned URL keeps
    signing the type the client reported, because a presigned PUT requires the
    client's ``Content-Type`` header to match the signature exactly — substituting a
    resolved type here would make the upload fail with a 403.

    Args:
        file_name: Original file name (used for the extension lookup).
        file_type: MIME type reported by the client, if any.

    Returns:
        The resolved MIME type, or the original value when nothing better is known.
    """
    reported = (file_type or "").strip().lower()
    if reported not in GENERIC_CONTENT_TYPES:
        return reported

    name = file_name or ""
    if "." in name:
        extension = name.rsplit(".", 1)[-1].lower().strip()
        resolved = EXTENSION_CONTENT_TYPES.get(extension)
        if resolved:
            return resolved

    return reported
