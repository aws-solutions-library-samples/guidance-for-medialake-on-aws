"""Key layout of the pipeline state store (spec pipeline-state-live-entities).

Pure and stdlib-only on purpose: the trigger worker ships as its own small zip
(``layers/build_config/buildspec-pipeline-trigger.yml``) and builds the trigger and
single-flight keys with this module, and both node middlewares build the same keys
from their own copies. ``contracts/pipeline-state/key-vectors.json`` pins all three.

Partitions (one partition key per pipeline, so ``dynamodb:LeadingKeys`` can confine
a pipeline role to its own rows and keep trigger rows read-only to its steps):

- ``TENANT#{t}#PIPE#{p}#TRIG`` — compound-trigger rows (``TS#…``) and single-flight
  gates (``SF#{gk}``), written only by the trigger worker;
- ``TENANT#{t}#PIPE#{p}#STATE#{s}`` — state rows, ``s`` in ``0 … partitions-1``.

Sort keys inside a state shard:

- pipeline scope  ``PS#{ns}#G#{gk}#N#{name}``
- step scope      ``SS#{ns}#I#{instance_id}#G#{gk}#N#{name}``
- execution scope ``XS#{execution_id}#N#{name}``

The ``#EXP#`` and ``#EXPMETA#`` partition segments are reserved for cross-pipeline
exports. Nothing here builds them.
"""

from __future__ import annotations

import base64
import hashlib
import re

#: The most state shards a pipeline may declare. Erasure and epoch sweeps
#: query every one of them, because ``partitions`` may have been different before.
MAX_PARTITIONS = 16
#: Shards of the reconciler's ``OPEN`` index.
OPEN_SHARDS = 8
#: The group of a pipeline that declares no group key.
SENTINEL_GROUP = "_"
#: A raw group value kept verbatim. ``#`` and ``~`` are outside the class, so a
#: prefix query is never ambiguous and a hashed value never equals a raw one.
_RAW_GROUP = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
#: Characters of the base32 SHA-256 a hashed group keeps.
_HASHED_GROUP_CHARS = 26
#: A document name.
DOCUMENT_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
#: Sorts after every character a document name may hold; the group-list cursor
#: resumes after ``…#G#{gk}#~`` so it never splits a group.
AFTER_GROUP = "~"
#: Serialized documents larger than this go to S3.
INLINE_THRESHOLD_BYTES = 128 * 1024

SCOPE_PIPELINE = "pipeline"
SCOPE_STEP = "step"
SCOPE_EXECUTION = "execution"
SCOPE_TRIGGER = "trigger"
STATE_SCOPES = (SCOPE_PIPELINE, SCOPE_STEP, SCOPE_EXECUTION)


def encode_group(raw: str) -> str:
    """The encoded group ``gk`` for a resolved raw group value.

    The raw value when it matches ``^[A-Za-z0-9._:-]{1,128}$`` and is not exactly
    ``_``; otherwise ``~`` plus the first 26 characters of the lower-case,
    unpadded base32 SHA-256 of the raw value. The empty string (an ungrouped
    pipeline) is the sentinel group ``_``. A resolved value of exactly ``_`` is
    always hashed, so it can never meet the sentinel.
    """
    if raw == "":
        return SENTINEL_GROUP
    if raw != SENTINEL_GROUP and _RAW_GROUP.fullmatch(raw):
        return raw
    digest = hashlib.sha256(raw.encode("utf-8")).digest()
    encoded = base64.b32encode(digest).decode("ascii").rstrip("=").lower()
    return "~" + encoded[:_HASHED_GROUP_CHARS]


def shard_for(value: str, partitions: int) -> int:
    """First byte of SHA-256(``value``) mod ``partitions``.

    ``value`` is the encoded group for pipeline and step rows and the execution id
    for execution rows, so every document of one group lives in one shard.
    """
    if partitions < 1:
        raise ValueError("partitions must be at least 1")
    return hashlib.sha256(value.encode("utf-8")).digest()[0] % partitions


def namespace(epoch: int, *, test: bool = False) -> str:
    """``e{epoch}`` for deployed runs, ``t{epoch}`` for test runs."""
    return f"{'t' if test else 'e'}{int(epoch)}"


# -- partitions --------------------------------------------------------------


def pipeline_prefix(tenant_id: str, pipeline_id: str) -> str:
    return f"TENANT#{tenant_id}#PIPE#{pipeline_id}"


def trigger_pk(tenant_id: str, pipeline_id: str) -> str:
    return f"{pipeline_prefix(tenant_id, pipeline_id)}#TRIG"


def state_pk(tenant_id: str, pipeline_id: str, shard: int) -> str:
    return f"{pipeline_prefix(tenant_id, pipeline_id)}#STATE#{int(shard)}"


def state_pks(tenant_id: str, pipeline_id: str, partitions: int) -> list[str]:
    """Every state partition value of a pipeline with ``partitions`` shards."""
    return [state_pk(tenant_id, pipeline_id, s) for s in range(partitions)]


# -- sort keys ---------------------------------------------------------------


def trigger_sk(trigger_instance_id: str, asset_id: str) -> str:
    return f"TS#{trigger_instance_id}#{asset_id}"


def single_flight_sk(gk: str) -> str:
    return f"SF#{gk}"


def pipeline_group_prefix(ns: str) -> str:
    """Prefix of every pipeline-scope row of a namespace (all groups)."""
    return f"PS#{ns}#G#"


def pipeline_doc_prefix(ns: str, gk: str) -> str:
    return f"PS#{ns}#G#{gk}#N#"


def pipeline_sk(ns: str, gk: str, name: str) -> str:
    return f"{pipeline_doc_prefix(ns, gk)}{name}"


def step_group_prefix(ns: str, instance_id: str) -> str:
    return f"SS#{ns}#I#{instance_id}#G#"


def step_doc_prefix(ns: str, instance_id: str, gk: str) -> str:
    return f"SS#{ns}#I#{instance_id}#G#{gk}#N#"


def step_sk(ns: str, instance_id: str, gk: str, name: str) -> str:
    return f"{step_doc_prefix(ns, instance_id, gk)}{name}"


def execution_doc_prefix(execution_id: str) -> str:
    return f"XS#{execution_id}#N#"


def execution_sk(execution_id: str, name: str) -> str:
    return f"{execution_doc_prefix(execution_id)}{name}"


def state_key(
    *,
    tenant_id: str,
    pipeline_id: str,
    partitions: int,
    scope: str,
    ns: str,
    gk: str = SENTINEL_GROUP,
    instance_id: str = "",
    execution_id: str = "",
    name: str,
) -> dict[str, str]:
    """``{PK, SK}`` of one state document."""
    if scope == SCOPE_PIPELINE:
        shard = shard_for(gk, partitions)
        sk = pipeline_sk(ns, gk, name)
    elif scope == SCOPE_STEP:
        shard = shard_for(gk, partitions)
        sk = step_sk(ns, instance_id, gk, name)
    elif scope == SCOPE_EXECUTION:
        shard = shard_for(execution_id, partitions)
        sk = execution_sk(execution_id, name)
    else:
        raise ValueError(f"unknown state scope {scope!r}")
    return {"PK": state_pk(tenant_id, pipeline_id, shard), "SK": sk}


# -- reconciler index ------------------------------------------------


def open_pk(pipeline_id: str) -> str:
    return f"OPEN#{hashlib.sha256(pipeline_id.encode('utf-8')).digest()[0] % OPEN_SHARDS}"


def open_sk(updated_at: str, pipeline_id: str) -> str:
    return f"{updated_at}#{pipeline_id}"


# -- overflow ----------------------------------------------------------


def overflow_prefix(tenant_id: str, pipeline_id: str) -> str:
    return f"pipeline-state/{tenant_id}/{pipeline_id}/"


def overflow_key(
    tenant_id: str, pipeline_id: str, scope: str, sk: str, revision: int, nonce: str
) -> str:
    """S3 key of one overflowed revision of a document."""
    h = hashlib.sha256(sk.encode("utf-8")).hexdigest()[:32]
    return f"{overflow_prefix(tenant_id, pipeline_id)}{scope}/{h}/{int(revision)}-{nonce}.json"
