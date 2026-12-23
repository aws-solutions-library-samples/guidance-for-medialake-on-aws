"""Copy a file from any byte source into S3, in slices, across short Lambda runs.

Knows nothing about any one source system (decision R5.48). See ``runner`` for the contract.
"""

from .ledger import CopyLedger, CopyState, DynamoCopyLedger, PartRecord
from .planner import CopyPlan, plan_copy
from .runner import CopyResult, copy_to_s3
from .source import ByteSource, Checksum, SourceChanged, SourceObject

__all__ = [
    "ByteSource",
    "Checksum",
    "CopyLedger",
    "CopyPlan",
    "CopyResult",
    "CopyState",
    "DynamoCopyLedger",
    "PartRecord",
    "SourceChanged",
    "SourceObject",
    "copy_to_s3",
    "plan_copy",
]
