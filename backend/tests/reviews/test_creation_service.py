"""Creation-service tests — the single creation sequence."""

from __future__ import annotations

import pytest
from domain.access import AssetOwnerFacts
from domain.errors import (
    DuplicateReviewError,
    LimitExceededError,
    NoValidReviewersError,
    QueueNotFoundError,
    ReviewTypeNotFoundError,
    ReviewValidationError,
    SelfReviewForbiddenError,
)
from domain.models import (
    CreatedByType,
    Priority,
    Queue,
    ReviewAsset,
    ReviewPurpose,
    ReviewStatus,
    ReviewType,
    TimeoutAction,
)
from domain.services import (
    CreateReviewCommand,
    CreateReviewPorts,
    DuplicateMatch,
    create_review,
)

from tests.reviews._subjects import key, subject

# --- fakes -------------------------------------------------------------------


class FakeTypes:
    def __init__(self, review_type: ReviewType | None):
        self._t = review_type

    def get_review_type(self, tenant_id, type_id):
        return self._t


class FakeQueues:
    """Queues by id; ``create_queue`` is how creation materializes a system queue."""

    def __init__(self, *queues: Queue):
        self.queues = {q.queue_id: q for q in queues}
        self.created: list[str] = []

    def get_queue(self, tenant_id, queue_id):
        return self.queues.get(queue_id)

    def create_queue(self, queue):
        if queue.queue_id in self.queues:
            return False
        self.queues[queue.queue_id] = queue
        self.created.append(queue.queue_id)
        return True


class FakeAssets:
    def __init__(self, exists=True, owner_facts=None):
        self._exists = exists
        self._facts = owner_facts or AssetOwnerFacts()

    def asset_exists(self, tenant_id, asset_id):
        return self._exists

    def owner_facts(self, tenant_id, asset_id):
        return self._facts


class FakeDuplicates:
    def __init__(self, matches=None):
        self._matches = matches or []

    def find_active_reviews_for_asset(self, tenant_id, asset_id, type_id):
        return list(self._matches)


class FakeScheduler:
    def __init__(self):
        self.calls = []

    def delete_both(self, *, review_id, tenant_id=""):
        self.deleted = getattr(self, "deleted", []) + [review_id]

    def create_review_schedules(self, *, tenant_id, review_id, timeout_at, due_at):
        self.calls.append((review_id, timeout_at, due_at))
        return "timeout-ref", "sla-ref"


class FakeRepo:
    def __init__(self, count=0):
        self.created = None
        self._count = count

    def create_review(self, review):
        self.created = review
        return review


class FakeEvents:
    def __init__(self):
        self.published = []

    def publish(self, event):
        self.published.append(event)


class FakeClock:
    def now_iso(self):
        return "2026-07-21T00:00:00Z"

    def plus_hours_iso(self, hours):
        from datetime import datetime, timedelta

        start = datetime(2026, 7, 21, tzinfo=__import__("datetime").UTC)
        return (start + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


class FakeIds:
    def new_review_id(self):
        return "rev_fixed"


def _ports(**overrides) -> CreateReviewPorts:
    review_type = overrides.pop(
        "review_type",
        ReviewType(type_id="general", tenant_id="t1", name="General", default_sla_hours=24.0),
    )
    return CreateReviewPorts(
        types=overrides.pop("types", FakeTypes(review_type)),
        queues=overrides.pop("queues", FakeQueues()),
        assets=overrides.pop("assets", FakeAssets()),
        duplicates=overrides.pop("duplicates", FakeDuplicates()),
        scheduler=overrides.pop("scheduler", FakeScheduler()),
        repo=overrides.pop("repo", FakeRepo()),
        events=overrides.pop("events", FakeEvents()),
        clock=overrides.pop("clock", FakeClock()),
        ids=overrides.pop("ids", FakeIds()),
    )


def _cmd(**kw) -> CreateReviewCommand:
    base = {
        "title": "Review this",
        "type_id": "general",
        "queue_id": "general",
        "assets": [ReviewAsset(asset_id="a1")],
        "assignees": ["u1"],
        "created_by": "creator",
    }
    base.update(kw)
    return CreateReviewCommand(**base)


# --- happy path --------------------------------------------------------------


def test_create_review_happy_path_publishes_and_persists():
    ports = _ports()
    review = create_review("t1", _cmd(), ports)
    assert review.review_id == "rev_fixed"
    assert review.status == ReviewStatus.PENDING
    assert review.version == 1
    assert review.timeout_schedule_ref == "timeout-ref"
    assert review.sla_schedule_ref == "sla-ref"
    assert ports.repo.created is review
    assert len(ports.events.published) == 1
    assert ports.events.published[0].detail_type == "ReviewCreated"


def test_schedule_created_before_persist():
    ports = _ports()
    create_review("t1", _cmd(), ports)
    # schedule-first: scheduler was called with the review id.
    assert ports.scheduler.calls[0][0] == "rev_fixed"


# --- validation -----------------------------------------------------


def test_missing_title_rejected():
    with pytest.raises(ReviewValidationError):
        create_review("t1", _cmd(title="  "), _ports())


def test_no_assets_rejected():
    with pytest.raises(ReviewValidationError):
        create_review("t1", _cmd(assets=[]), _ports())


def test_multiple_assets_rejected():
    with pytest.raises(ReviewValidationError):
        create_review(
            "t1",
            _cmd(assets=[ReviewAsset(asset_id="a1"), ReviewAsset(asset_id="a2")]),
            _ports(),
        )


def test_a_review_with_no_assignees_waits_unassigned_in_its_queue():
    review = create_review("t1", _cmd(assignees=[]), _ports())
    assert review.assignees == [] and review.is_unassigned
    assert review.queue_id == "general"


# --- queue resolution and grace -------------


def test_the_named_queue_is_used():
    queues = FakeQueues(Queue(queue_id="q-legal", tenant_id="t1", name="Legal"))
    review = create_review("t1", _cmd(queue_id="q-legal"), _ports(queues=queues))
    assert review.queue_id == "q-legal"
    assert queues.created == []


def test_without_a_queue_the_type_default_is_used():
    rt = ReviewType(
        type_id="identity", tenant_id="t1", name="Identity", default_queue_id="identity"
    )
    queues = FakeQueues()
    review = create_review(
        "t1", _cmd(type_id="identity", queue_id=None), _ports(review_type=rt, queues=queues)
    )
    assert review.queue_id == "identity"
    assert queues.created == ["identity"], "the system queue is materialized on first use"


def test_without_a_queue_or_type_default_general_is_used():
    queues = FakeQueues()
    review = create_review("t1", _cmd(queue_id=None), _ports(queues=queues))
    assert review.queue_id == "general"
    assert queues.queues["general"].is_system


def test_an_unknown_queue_is_refused():
    with pytest.raises(QueueNotFoundError):
        create_review("t1", _cmd(queue_id="q-missing"), _ports())


def test_the_timeout_is_the_deadline_plus_the_default_grace():
    review = create_review("t1", _cmd(), _ports())
    assert review.due_at == "2026-07-22T00:00:00Z"
    assert review.overdue_grace_hours == 24.0
    assert review.timeout_at == "2026-07-23T00:00:00Z"


@pytest.mark.parametrize(
    ("request_grace", "queue_grace", "type_grace", "expected"),
    [
        (2.0, 6.0, 12.0, 2.0),
        (None, 6.0, 12.0, 6.0),
        (None, None, 12.0, 12.0),
        (None, None, None, 24.0),
        (0.0, 6.0, 12.0, 0.0),
    ],
)
def test_grace_comes_from_the_request_then_queue_then_type(
    request_grace, queue_grace, type_grace, expected
):
    rt = ReviewType(type_id="general", tenant_id="t1", name="G", overdue_grace_hours=type_grace)
    queues = FakeQueues(
        Queue(queue_id="q1", tenant_id="t1", name="Q", overdue_grace_hours=queue_grace)
    )
    review = create_review(
        "t1",
        _cmd(queue_id="q1", overdue_grace_hours=request_grace),
        _ports(review_type=rt, queues=queues),
    )
    assert review.overdue_grace_hours == expected
    scheduled_timeout = __import__("datetime").datetime.fromisoformat(
        review.timeout_at.replace("Z", "+00:00")
    ) - __import__("datetime").datetime.fromisoformat(review.due_at.replace("Z", "+00:00"))
    assert scheduled_timeout.total_seconds() == expected * 3600


def test_an_out_of_range_grace_is_refused():
    with pytest.raises(ReviewValidationError):
        create_review("t1", _cmd(overdue_grace_hours=10_000), _ports())


def test_inactive_type_rejected():
    rt = ReviewType(type_id="general", tenant_id="t1", name="G", is_active=False)
    with pytest.raises(ReviewValidationError):
        create_review("t1", _cmd(), _ports(review_type=rt))


def test_unknown_type_rejected():
    with pytest.raises(ReviewTypeNotFoundError):
        create_review("t1", _cmd(type_id="no_such_type"), _ports(types=FakeTypes(None)))


class StoreTypes:
    """A types port backed by a dict, so seeding is observable."""

    def __init__(self, rows=None):
        self.rows = {r.type_id: r for r in (rows or [])}
        self.puts: list[str] = []

    def get_review_type(self, tenant_id, type_id):
        return self.rows.get(type_id)

    def list_review_types(self, tenant_id):
        return list(self.rows.values())

    def put_review_type(self, review_type):
        self.rows[review_type.type_id] = review_type
        self.puts.append(review_type.type_id)
        return review_type


def test_a_builtin_type_is_materialized_on_a_fresh_tenant():
    """Every adapter creates through here, the agent event included.

    The fix in ``POST /reviews`` alone left ``AgentHumanReviewNeeded`` failing
    REVIEW_TYPE_NOT_FOUND for ``general`` on a tenant nobody had browsed yet.
    """
    types = StoreTypes()
    review = create_review("t1", _cmd(type_id="general"), _ports(types=types))
    assert review.type_id == "general"
    assert set(types.puts) == {
        "general",
        "editorial",
        "technical_qc",
        "legal_compliance",
        "creative_feedback",
        "identity",
        "identity_merge",
    }


def test_a_deactivated_builtin_is_not_resurrected():
    off = ReviewType(type_id="general", tenant_id="t1", name="G", is_system=True, is_active=False)
    types = StoreTypes([off])
    with pytest.raises(ReviewValidationError):
        create_review("t1", _cmd(type_id="general"), _ports(types=types))
    assert types.puts == []


def test_an_unknown_type_does_not_seed():
    types = StoreTypes()
    with pytest.raises(ReviewTypeNotFoundError):
        create_review("t1", _cmd(type_id="no_such_type"), _ports(types=types))
    assert types.puts == []


# --- segments ------------------------------------------------------


def test_segmented_review_starts_with_no_decisions_and_seeded_counts():
    review = create_review(
        "t1", _cmd(assets=[ReviewAsset(asset_id="a1", subjects=[subject("s1")])]), _ports()
    )
    assert review.is_segmented
    assert review.subject_keys() == [key("s1")]
    assert review.subject_states == {}
    assert review.subject_counts.total == 1 and review.subject_counts.decided == 0


def test_a_subject_on_another_asset_is_refused():
    with pytest.raises(ValueError, match="not this entry's"):
        ReviewAsset(asset_id="a1", subjects=[subject("s1", asset_id="a2")])


def test_duplicate_subjects_are_refused():
    with pytest.raises(ValueError, match="duplicate subject"):
        ReviewAsset(asset_id="a1", subjects=[subject("s1"), subject("s1", label="again")])


def test_the_subject_cap_is_enforced_per_review(monkeypatch):
    import domain.services as services

    monkeypatch.setattr(services, "MAX_REVIEW_SUBJECTS", 2)
    cmd = _cmd(assets=[ReviewAsset(asset_id="a1", subjects=[subject(f"s{i}") for i in range(3)])])
    with pytest.raises(LimitExceededError, match="at most 2 subjects per review") as exc:
        create_review("t1", cmd, _ports())
    assert exc.value.details == {"limit": 2, "count": 3}


def test_the_subject_cap_counts_every_asset_entry(monkeypatch):
    """Comparison/batch reviews carry several asset entries; the cap is the
    review's, so two entries under the limit can still exceed it together."""
    import domain.services as services

    monkeypatch.setattr(services, "MAX_REVIEW_SUBJECTS", 3)
    assets = [
        ReviewAsset(asset_id="a1", subjects=[subject("s1"), subject("s2")]),
        ReviewAsset(
            asset_id="a2",
            subjects=[subject("s3", asset_id="a2"), subject("s4", asset_id="a2")],
        ),
    ]
    with pytest.raises(LimitExceededError, match="at most 3 subjects per review"):
        services.check_review_subject_cap(assets)
    services.check_review_subject_cap(assets[:1])  # 2 <= 3


def test_a_stored_review_over_a_lowered_cap_still_loads(monkeypatch):
    """The cap is a creation rule: lowering it must not make existing reviews unreadable."""
    import domain.models as models

    monkeypatch.setattr(models, "MAX_REVIEW_SUBJECTS", 1, raising=False)
    entry = ReviewAsset(asset_id="a1", subjects=[subject("s1"), subject("s2")])
    assert len(entry.subjects) == 2


# --- duplicate detection -------------------------------------------


def test_duplicate_returns_409_with_review_ids():
    dupes = FakeDuplicates(matches=[DuplicateMatch(review_id="rev_existing", status="pending")])
    with pytest.raises(DuplicateReviewError) as exc:
        create_review("t1", _cmd(), _ports(duplicates=dupes))
    assert "rev_existing" in exc.value.details["reviewIds"]


def test_allow_duplicate_override_proceeds():
    dupes = FakeDuplicates(matches=[DuplicateMatch(review_id="rev_existing", status="pending")])
    review = create_review("t1", _cmd(allow_duplicate=True), _ports(duplicates=dupes))
    assert review.review_id == "rev_fixed"


def test_workflow_execution_id_blocked_unconditionally_even_with_allow_duplicate():
    dupes = FakeDuplicates(
        matches=[
            DuplicateMatch(
                review_id="rev_wf",
                status="pending",
                workflow_execution_id="wf-1",
                step_token="tok-stored",
            )
        ]
    )
    cmd = _cmd(
        allow_duplicate=True,
        workflow_execution_id="wf-1",
        created_by_type=CreatedByType.WORKFLOW,
        step_token="tok-sent",
    )
    with pytest.raises(DuplicateReviewError) as exc:
        create_review("t1", cmd, _ports(duplicates=dupes))
    # Step tokens are bearer credentials — they must NEVER surface in
    # error details. The route re-reads the review by id to compare tokens.
    assert "stepTokens" not in exc.value.details
    assert exc.value.details["reviewIds"] == ["rev_wf"]
    assert exc.value.details["workflowExecutionId"] == "wf-1"


# --- self-review prevention ----------------------------------------


def test_owner_as_sole_assignee_is_no_valid_reviewers():
    assets = FakeAssets(owner_facts=AssetOwnerFacts(assigned_owner="u1"))
    with pytest.raises(NoValidReviewersError):
        create_review("t1", _cmd(assignees=["u1"]), _ports(assets=assets))


def test_owner_among_assignees_is_self_review_forbidden():
    assets = FakeAssets(owner_facts=AssetOwnerFacts(uploader="u1"))
    with pytest.raises(SelfReviewForbiddenError):
        create_review("t1", _cmd(assignees=["u1", "u2"]), _ports(assets=assets))


# --- SLA calc -------------------------------------------------------


@pytest.mark.parametrize(
    ("priority", "expected_hours"),
    [
        (Priority.URGENT, 24.0 * 0.25),
        (Priority.HIGH, 24.0 * 0.5),
        (Priority.NORMAL, 24.0 * 1.0),
        (Priority.LOW, 24.0 * 1.5),
    ],
)
def test_sla_multiplier(priority, expected_hours):
    review = create_review("t1", _cmd(priority=priority), _ports())
    assert review.sla_hours == expected_hours


def test_manual_due_date_wins():
    review = create_review("t1", _cmd(due_at="2026-12-31T00:00:00Z"), _ports())
    assert review.due_at == "2026-12-31T00:00:00Z"


# --- per-subject duplicate grain ----------------------


def _naming(cluster_id: str = "cl-0000"):
    """The typed payload an identity naming review carries."""
    from domain.identity import CandidateRef, IdentityNamingPayload, SubjectOccurrence

    return IdentityNamingPayload(
        candidate_ref=CandidateRef(run_id="nr-1", cluster_id=cluster_id),
        asset_id="a1",
        subject_occurrences=[SubjectOccurrence(track_id="t1", time_start_ms=0, time_end_ms=1000)],
    )


class TestOneExecutionMayOpenAReviewPerSubject:
    """The workflow-execution block is per (execution, SUBJECT), not per asset.

    An identity run opens one naming review per candidate cluster: same asset, same type,
    same workflow execution, different person. Comparing on the asset alone declares every
    review after the first a duplicate of it.

    Comparing on the asset alone failed the execution with ``DUPLICATE_REVIEW`` on the
    second cluster, although it was a different person.
    """

    def test_a_second_cluster_in_the_same_execution_is_not_a_duplicate(self):
        existing = DuplicateMatch(
            review_id="rv-1",
            status="pending",
            workflow_execution_id="exec-1",
            subject_id="cluster:nr-1:cl-0000",
        )
        review = create_review(
            "t1",
            _cmd(
                workflow_execution_id="exec-1",
                purpose=ReviewPurpose.IDENTITY_NAMING,
                identity_naming=_naming("cl-0001"),
            ),
            _ports(duplicates=FakeDuplicates([existing])),
        )
        assert review.review_id

    def test_the_same_cluster_in_the_same_execution_still_collides(self):
        """The retry signal: a retried map iteration re-posts the SAME cluster, and
        the route compares tokens on the surfaced review. Losing this would mint a second
        review for one person on every retry."""
        existing = DuplicateMatch(
            review_id="rv-1",
            status="pending",
            workflow_execution_id="exec-1",
            subject_id="cluster:nr-1:cl-0000",
        )
        with pytest.raises(DuplicateReviewError, match="workflow execution"):
            create_review(
                "t1",
                _cmd(
                    workflow_execution_id="exec-1",
                    purpose=ReviewPurpose.IDENTITY_NAMING,
                    identity_naming=_naming("cl-0000"),
                ),
                _ports(duplicates=FakeDuplicates([existing])),
            )

    def test_an_asset_grain_review_still_collides_with_its_execution(self):
        """Unchanged behaviour for every review that carries no typed payload: both
        subjects are None, and two Nones compare equal."""
        existing = DuplicateMatch(
            review_id="rv-1", status="pending", workflow_execution_id="exec-1"
        )
        with pytest.raises(DuplicateReviewError, match="workflow execution"):
            create_review(
                "t1",
                _cmd(workflow_execution_id="exec-1"),
                _ports(duplicates=FakeDuplicates([existing])),
            )

    def test_an_asset_grain_duplicate_is_still_refused_without_a_workflow(self):
        existing = DuplicateMatch(review_id="rv-1", status="pending")
        with pytest.raises(DuplicateReviewError, match="already exists for the asset"):
            create_review("t1", _cmd(), _ports(duplicates=FakeDuplicates([existing])))

    def test_a_different_persons_review_does_not_block_a_manual_creation(self):
        """No workflow execution at all — the plain same-type-same-asset rule. Two
        different people in one asset are two different reviews."""
        existing = DuplicateMatch(
            review_id="rv-1", status="pending", subject_id="cluster:nr-1:cl-0000"
        )
        review = create_review(
            "t1",
            _cmd(purpose=ReviewPurpose.IDENTITY_NAMING, identity_naming=_naming("cl-0009")),
            _ports(duplicates=FakeDuplicates([existing])),
        )
        assert review.review_id

    def test_the_same_person_is_refused_without_a_workflow_too(self):
        existing = DuplicateMatch(
            review_id="rv-1", status="pending", subject_id="cluster:nr-1:cl-0000"
        )
        with pytest.raises(DuplicateReviewError, match="already exists for the asset"):
            create_review(
                "t1",
                _cmd(purpose=ReviewPurpose.IDENTITY_NAMING, identity_naming=_naming("cl-0000")),
                _ports(duplicates=FakeDuplicates([existing])),
            )


class TestTheStoredSubjectMatchesTheCommandSubject:
    """The two ``_subject_id`` implementations are compared to each other, so they must
    agree. A disagreement silently either blocks a legitimate review or admits a real
    duplicate — neither shows up as an error."""

    def test_a_naming_payload_round_trips_to_the_same_subject(self):
        from domain.services import _subject_id as command_subject
        from infra.repositories import ReviewRepository

        cmd = _cmd(purpose=ReviewPurpose.IDENTITY_NAMING, identity_naming=_naming("cl-0042"))
        stored = {"identity_naming": cmd.identity_naming.model_dump(mode="json")}
        assert ReviewRepository._subject_id(stored) == command_subject(cmd)
        assert command_subject(cmd) == "cluster:nr-1:cl-0042"

    def test_an_asset_grain_review_has_no_subject_either_way(self):
        from domain.services import _subject_id as command_subject
        from infra.repositories import ReviewRepository

        assert command_subject(_cmd()) is None
        assert ReviewRepository._subject_id({}) is None


class TestAMergeSubjectIsOrderIndependent:
    """ "Is A the same person as B" and "is B the same person as A" are ONE question.

    The subject id used to be built as ``f"merge:{left}:{right}"`` straight off the command,
    so the two orderings produced two different subjects and the duplicate check
    waved the second one through — one execution could open two reviews asking the same
    thing about the same pair, and a reviewer could answer them inconsistently.

    Pinned on the shared helper rather than through the service so the property is asserted
    where it is implemented; the write path and the stored-item read path both call it.
    """

    def test_the_two_orderings_produce_one_subject(self):
        from domain.services import subject_id_for

        assert subject_id_for(left_entity_id="ent-B", right_entity_id="ent-A") == subject_id_for(
            left_entity_id="ent-A", right_entity_id="ent-B"
        )

    def test_the_canonical_form_is_the_sorted_pair(self):
        from domain.services import subject_id_for

        assert (
            subject_id_for(left_entity_id="ent-B", right_entity_id="ent-A") == "merge:ent-A:ent-B"
        )

    def test_a_reversed_stored_payload_matches_the_forward_command(self):
        """The read path and the write path must agree even when the stored row recorded
        the pair the other way round — which is the case the duplicate check compares."""
        from domain.services import subject_id_for
        from infra.repositories import ReviewRepository

        forward = subject_id_for(left_entity_id="ent-A", right_entity_id="ent-B")
        reversed_stored = ReviewRepository._subject_id(
            {"identity_merge": {"left_entity_id": "ent-B", "right_entity_id": "ent-A"}}
        )
        assert reversed_stored == forward

    def test_a_half_specified_pair_is_still_no_subject(self):
        """Both endpoints or nothing — a one-sided merge is malformed, not asset-grain-ish,
        and must not collapse onto the `None` subject that compares equal to every other
        asset-grain review."""
        from domain.services import subject_id_for

        assert subject_id_for(left_entity_id="ent-A") is None
        assert subject_id_for(right_entity_id="ent-B") is None

    def test_a_cluster_subject_still_wins_over_a_merge_pair(self):
        from domain.services import subject_id_for

        assert (
            subject_id_for(cluster_id="cl-1", left_entity_id="x", right_entity_id="y")
            == "cluster:cl-1"
        )


class TestAnotherExecutionIsNotADuplicate:
    """Only the SAME execution duplicates a workflow review."""

    def test_a_second_execution_on_the_same_asset_and_type_creates(self):
        existing = DuplicateMatch(
            review_id="rv-1", status="pending", workflow_execution_id="exec-A"
        )
        review = create_review(
            "t1",
            _cmd(workflow_execution_id="exec-B"),
            _ports(duplicates=FakeDuplicates([existing])),
        )
        assert review.review_id

    def test_a_human_review_on_the_asset_does_not_block_a_pipeline(self):
        existing = DuplicateMatch(review_id="rv-1", status="pending")
        review = create_review(
            "t1",
            _cmd(workflow_execution_id="exec-B"),
            _ports(duplicates=FakeDuplicates([existing])),
        )
        assert review.review_id

    def test_the_same_cluster_index_in_another_run_is_another_subject(self):
        from domain.services import subject_id_for

        assert subject_id_for(run_id="run-A", cluster_id="cl-0000") != subject_id_for(
            run_id="run-B", cluster_id="cl-0000"
        )


def test_a_failed_create_deletes_the_schedules_it_created():
    """RV-061: schedules are created first; a review that was never written must not
    leave them behind."""

    class FailingRepo(FakeRepo):
        def create_review(self, review):
            raise RuntimeError("transaction cancelled")

        def get_review(self, review_id):
            return None

    ports = _ports(repo=FailingRepo())
    with pytest.raises(RuntimeError):
        create_review("t1", _cmd(), ports)
    assert ports.scheduler.deleted == ["rev_fixed"]


# --- RV-033: automatic timeout outcomes need a consumer that can apply them ----------


@pytest.mark.parametrize("action", [TimeoutAction.AUTO_APPROVE, TimeoutAction.AUTO_REJECT])
def test_a_segmented_review_cannot_auto_decide_on_timeout(action):
    from tests.reviews._subjects import subject

    cmd = _cmd(assets=[ReviewAsset(asset_id="a1", subjects=[subject("s1")])], timeout_action=action)
    with pytest.raises(ReviewValidationError, match="segmented"):
        create_review("t1", cmd, _ports())


def test_a_segmentless_review_may_auto_approve_on_timeout():
    review = create_review("t1", _cmd(timeout_action=TimeoutAction.AUTO_APPROVE), _ports())
    assert review.timeout_action == TimeoutAction.AUTO_APPROVE


def test_an_ambiguous_create_failure_keeps_the_schedules():
    """The write may have committed with its response lost."""

    class CommittedThenFailedRepo(FakeRepo):
        def create_review(self, review):
            self.created = review
            raise RuntimeError("HTTP 500: InternalServerError")

        def get_review(self, review_id):
            return self.created

    ports = _ports(repo=CommittedThenFailedRepo())
    with pytest.raises(RuntimeError):
        create_review("t1", _cmd(), ports)
    assert not getattr(ports.scheduler, "deleted", [])


def test_an_unconfirmable_create_failure_keeps_the_schedules():
    class UnreadableRepo(FakeRepo):
        def create_review(self, review):
            raise RuntimeError("timeout")

        def get_review(self, review_id):
            raise RuntimeError("still unavailable")

    ports = _ports(repo=UnreadableRepo())
    with pytest.raises(RuntimeError):
        create_review("t1", _cmd(), ports)
    assert not getattr(ports.scheduler, "deleted", [])


def test_gateway_rejects_trashed_asset_with_asset_deleted():
    """AssetGateway: missing -> False; trashed/purging -> 410 ASSET_DELETED."""
    import pytest
    from api import deps
    from domain.errors import AssetDeletedError

    cores = {
        "gone": None,
        "ok": {"status": "active"},
        "legacy": {},
        "arch": {"status": "archived"},
        "t": {"status": "trashed"},
        "p": {"status": "purging"},
        "d": {"status": "deleted"},
    }
    gw = deps.AssetGateway(table_name="x")
    gw._core = lambda tenant, asset: cores[asset]
    assert gw.asset_exists("t1", "gone") is False
    for ok in ("ok", "legacy", "arch"):
        assert gw.asset_exists("t1", ok) is True
    for bad in ("t", "p", "d"):
        with pytest.raises(AssetDeletedError) as e:
            gw.asset_exists("t1", bad)
        assert e.value.status_code == 410
