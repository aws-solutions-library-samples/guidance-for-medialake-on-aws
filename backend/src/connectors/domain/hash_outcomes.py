"""Content-hash outcome vocabulary, mirrored from ``assets.domain.content_hash``.

The compute worker lives in the **connectors** package and the state machine it
reports into lives in **assets**. Those are separate Lambda deployment packages, so
neither can import the other — the same constraint that makes
``schema/infra/constants.py`` duplicate the CDK resolver-route map.

So the vocabulary is duplicated here, deliberately and narrowly: only the two enums
the worker emits, not the adjudication logic or the classification sets. Parity is
held by ``backend/tests/connectors/domain/test_hash_outcomes_parity.py``, which
fails if either side gains, loses or renames a member — because a worker reporting
``crt_unavailable`` into a consumer that only knows ``crc_unavailable`` produces a
state nothing recognises, and the write would land as an unknown string rather than
as an error.

"""

from __future__ import annotations

from enum import StrEnum

__all__ = ["HashFailureReason", "HashState"]


class HashState(StrEnum):
    """Where an asset is in content-hash acquisition. Mirrors ``assets.domain``."""

    PRESENT = "present"
    PENDING = "pending"
    UNAVAILABLE = "unavailable"
    NOT_ATTEMPTABLE = "not_attemptable"


class HashFailureReason(StrEnum):
    """Why acquisition failed, named per the code path. Mirrors ``assets.domain``."""

    CRT_UNAVAILABLE = "crt_unavailable"
    CONSUMER_URL_UNCONFIGURED = "consumer_url_unconfigured"
    ATTACH_REJECTED = "attach_rejected"
    CROSS_ACCOUNT_NO_QUEUE = "cross_account_no_queue"
    ENQUEUE_FAILED = "enqueue_failed"
    SOURCE_UNREADABLE = "source_unreadable"
