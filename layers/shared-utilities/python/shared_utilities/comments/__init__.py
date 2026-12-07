"""Subject-agnostic comment engine.

Ad-hoc discussion comments attached to a subject — a platform ``Ref`` (a whole
asset, an asset segment, or an entity). The hosting domain
(assets now, entities later) provides a :class:`SubjectAdapter`; the
engine handles model, storage, threading/mentions, and side effects (events +
realtime) generically.
"""

from shared_utilities.comments.adapter import SubjectAdapter
from shared_utilities.comments.events import (
    REALTIME_DOMAIN,
    RT_CREATED,
    RT_DELETED,
    RT_UPDATED,
    CommentCreated,
    CommentDeleted,
    CommentUpdated,
    realtime_channel,
)
from shared_utilities.comments.models import (
    COMMENT_ENTITY_TYPE,
    DELETED_BODY_MARKER,
    MAX_COMMENT_BODY_LEN,
    MAX_COMMENT_DEPTH,
    MAX_COMMENTS_PER_ASSET,
    MAX_COMMENTS_PER_SUBJECT,
    MAX_MENTIONS_PER_COMMENT,
    Comment,
    MentionTarget,
    Principal,
    clamp_depth,
    normalize_mentions,
    parse_subject,
    subject_key,
    subject_owner,
)
from shared_utilities.comments.repository import CommentRepository, comment_sk, subject_index_pk
from shared_utilities.comments.service import CommentService

__all__ = [
    "COMMENT_ENTITY_TYPE",
    "DELETED_BODY_MARKER",
    "MAX_COMMENTS_PER_ASSET",
    "MAX_COMMENTS_PER_SUBJECT",
    "MAX_COMMENT_BODY_LEN",
    "MAX_COMMENT_DEPTH",
    "MAX_MENTIONS_PER_COMMENT",
    "REALTIME_DOMAIN",
    "RT_CREATED",
    "RT_DELETED",
    "RT_UPDATED",
    "Comment",
    "CommentCreated",
    "CommentDeleted",
    "CommentRepository",
    "CommentService",
    "CommentUpdated",
    "MentionTarget",
    "Principal",
    "SubjectAdapter",
    "clamp_depth",
    "comment_sk",
    "normalize_mentions",
    "parse_subject",
    "realtime_channel",
    "subject_index_pk",
    "subject_key",
    "subject_owner",
]
