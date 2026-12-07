"""Vector lanes run concurrently, and the answer does not depend on which finished first.

``_retrieve_semantic_outcomes`` used to walk its vector channels in a ``for`` loop. Each
lane independently embeds the query, queries its route and joins documents back — three
network round trips — so an N-lane profile paid N times one lane's latency while every
request sat waiting on I/O. The lanes now run on a thread pool.

Concurrency is only safe here because of one property, and these tests pin it: the
RESULT ORDER IS REBUILT FROM THE INPUT POSITION, never from completion order.
:func:`domain.fusion.rrf` documents that channel order decides tie-breaks, so collecting
in completion order would let two identical requests fuse differently and paginate
differently — a race that surfaces as an occasionally reshuffled page rather than as an
error, which is the hardest kind of bug to be handed.

"""

from __future__ import annotations

import threading
import time

import pytest
from api.routes import content_search
from api.routes.content_search import _ChannelTarget, _retrieve_semantic_outcomes
from domain.channel_execution import ChannelState, channel_ok, channel_skipped


class _Channel:
    """The attributes ``_retrieve_semantic_outcomes`` reads off a declared channel."""

    is_vector = True
    is_provider = False
    # Vector or provider: what the semantic pass selects on.
    is_semantic = True

    def __init__(self, retrieve_depth: int = 50) -> None:
        self.retrieve_depth = retrieve_depth


def _target(channel_id: str, *, vector: bool = True) -> _ChannelTarget:
    channel = _Channel() if vector else None
    if channel is not None and not vector:  # pragma: no cover - defensive
        raise AssertionError
    return _ChannelTarget(
        channel_id=channel_id,
        projection="asset",
        index=f"{channel_id}-index",
        channel=channel,
        dispatch=False,
    )


def _placeholder(channel_id: str) -> object:
    """The skipped outcome a vector channel carries into this function."""
    return channel_skipped(
        channel_id, f"{channel_id}-index", reason="vector_channel_not_dispatched"
    )


@pytest.fixture
def lanes(monkeypatch):
    """Patch the three lazily-imported collaborators the lanes call.

    Patched on the MODULES the function imports from, because the imports happen inside
    the call (so a keyword-only deployment never pays them) and therefore resolve at
    call time rather than at module import.
    """
    calls: list[str] = []

    def _fake_embed(text, model_id, *, tenant_id):  # pragma: no cover - not reached
        return [0.0]

    monkeypatch.setattr("infra.query_embedding_gateway.embed_query", _fake_embed, raising=False)
    monkeypatch.setattr(
        "infra.query_embedding_gateway.embed_query_with_source",
        lambda text, model_id, *, tenant_id: (
            _fake_embed(text, model_id, tenant_id=tenant_id),
            "model",
        ),
        raising=False,
    )
    monkeypatch.setattr(
        "infra.vector_route_gateway.query_route", lambda *a, **k: None, raising=False
    )
    return calls


def _install_retrieval(monkeypatch, fn):
    monkeypatch.setattr("infra.vector_retrieval.retrieve_vector_channel", fn, raising=False)


def _outcome_for(target, rows: int):
    return channel_ok(
        target.channel_id,
        target.index,
        documents=[{"id": f"{target.channel_id}-{i}"} for i in range(rows)],
    )


class TestOrderIsInputOrderNotCompletionOrder:
    def test_a_lane_that_finishes_last_still_lands_in_its_declared_position(
        self, lanes, monkeypatch
    ):
        """The FIRST channel is made the SLOWEST, so completion order is the exact reverse
        of declared order. Collecting as futures complete would put ``video`` first.

        This is the test that would fail if someone replaced the position map with an
        ``as_completed`` loop and an ``append``, which is the natural-looking refactor.
        """
        delays = {"audio": 0.15, "text": 0.05, "video": 0.0}

        def _retrieve(channel, **kw):
            channel_id = kw["index"].removesuffix("-index")
            time.sleep(delays[channel_id])
            return channel_ok(channel_id, kw["index"], documents=[{"id": channel_id}])

        _install_retrieval(monkeypatch, _retrieve)

        targets = tuple(_target(c) for c in ("audio", "text", "video"))
        outcomes = tuple(_placeholder(c) for c in ("audio", "text", "video"))

        result = _retrieve_semantic_outcomes(
            outcomes,
            targets,
            query_text="a president",
            tenant_id="t-1",
            semantic_requested=True,
        )

        assert [o.channel_id for o in result] == ["audio", "text", "video"]
        assert all(o.state is ChannelState.OK for o in result)

    def test_lexical_outcomes_keep_their_positions_between_vector_ones(self, lanes, monkeypatch):
        """A vector lane is REPLACED in place; a lexical outcome passes through untouched.

        Interleaved deliberately (vector, lexical, vector): a rebuild that appended the
        replaced lanes would still pass with the vector channels adjacent.
        """

        def _retrieve(channel, **kw):
            channel_id = kw["index"].removesuffix("-index")
            return channel_ok(channel_id, kw["index"], documents=[{"id": channel_id}])

        _install_retrieval(monkeypatch, _retrieve)

        vector_targets = (_target("audio"), _target("video"))
        lexical = channel_ok("keyword", "keyword-index", documents=[{"id": "k"}])
        outcomes = (_placeholder("audio"), lexical, _placeholder("video"))

        result = _retrieve_semantic_outcomes(
            outcomes,
            vector_targets,
            query_text="a president",
            tenant_id="t-1",
            semantic_requested=True,
        )

        assert [o.channel_id for o in result] == ["audio", "keyword", "video"]
        assert result[1] is lexical, "the lexical lane must be the same object, untouched"


class TestTheLanesActuallyOverlap:
    def test_three_lanes_do_not_run_one_after_another(self, lanes, monkeypatch):
        """Wall clock, not a mock assertion: three lanes that each block for 200ms finish
        in well under the 600ms a serial loop needs.

        A timing assertion is the only thing that can distinguish "submitted to a pool"
        from "iterated" — a call-count assertion passes either way. The threshold is
        deliberately loose (half of serial) so it is not a flake on a loaded runner.
        """
        block = 0.2

        def _retrieve(channel, **kw):
            time.sleep(block)
            channel_id = kw["index"].removesuffix("-index")
            return channel_ok(channel_id, kw["index"], documents=[])

        _install_retrieval(monkeypatch, _retrieve)

        targets = tuple(_target(c) for c in ("audio", "text", "video"))
        outcomes = tuple(_placeholder(c) for c in ("audio", "text", "video"))

        started = time.perf_counter()
        _retrieve_semantic_outcomes(
            outcomes,
            targets,
            query_text="a president",
            tenant_id="t-1",
            semantic_requested=True,
        )
        elapsed = time.perf_counter() - started

        assert elapsed < block * 3 * 0.5, (
            f"three {block}s lanes took {elapsed:.3f}s — that is a serial loop"
        )

    def test_the_lanes_really_are_on_different_threads(self, lanes, monkeypatch):
        """Named threads, so a future maintainer reading a flame graph or a log line can
        tell a lane apart from the handler thread.

        The lanes are held at a barrier rather than returning instantly. A pool spawns
        workers LAZILY, so two instant tasks legitimately both land on worker 0 — an
        earlier version of this test asserted two distinct names and failed on correct
        behaviour. Blocking until both lanes are in flight asserts the thing that
        actually matters: they can be in flight AT THE SAME TIME.
        """
        barrier = threading.Barrier(2, timeout=5)
        caller = threading.current_thread().name
        names: list[str] = []

        def _retrieve(channel, **kw):
            barrier.wait()
            names.append(threading.current_thread().name)
            channel_id = kw["index"].removesuffix("-index")
            return channel_ok(channel_id, kw["index"], documents=[])

        _install_retrieval(monkeypatch, _retrieve)

        targets = tuple(_target(c) for c in ("audio", "text"))
        outcomes = tuple(_placeholder(c) for c in ("audio", "text"))

        # A barrier of 2 that is never satisfied raises BrokenBarrierError, so this call
        # only returns at all if both lanes were genuinely concurrent.
        _retrieve_semantic_outcomes(
            outcomes,
            targets,
            query_text="q",
            tenant_id="t-1",
            semantic_requested=True,
        )

        assert len(set(names)) == 2, f"both lanes ran on {set(names)}"
        assert caller not in names, "a lane ran on the handler's own thread"
        assert all(n.startswith("vector-lane") for n in names), names


class TestTheSingleLaneCaseBypassesThePool:
    def test_one_lane_runs_on_the_calling_thread(self, lanes, monkeypatch):
        """A pool for one call adds a thread and a queue to do the same single call. The
        assertion is on the THREAD rather than on an internal, because that is the
        observable difference and it stays true through a refactor."""
        caller = threading.current_thread().name
        ran_on: list[str] = []

        def _retrieve(channel, **kw):
            ran_on.append(threading.current_thread().name)
            return channel_ok("audio", kw["index"], documents=[{"id": "a"}])

        _install_retrieval(monkeypatch, _retrieve)

        result = _retrieve_semantic_outcomes(
            (_placeholder("audio"),),
            (_target("audio"),),
            query_text="q",
            tenant_id="t-1",
            semantic_requested=True,
        )

        assert ran_on == [caller]
        assert result[0].state is ChannelState.OK


class TestFailuresStillTravelInTheOutcome:
    def test_a_failed_lane_does_not_take_down_the_others(self, lanes, monkeypatch):
        """``retrieve_vector_channel`` never raises — it returns the failure inside a
        ``ChannelOutcome``. Concurrency must not change that: an unavailable lane and a
        successful one come back side by side, each in its own position.

        Pinned because ``Future.result()`` RE-RAISES. If the no-raise contract upstream
        were ever broken, this arrangement would surface it as a 500 for the whole
        search rather than as one degraded lane, so the contract is worth an assertion
        at the boundary that now depends on it.
        """
        from domain.channel_execution import channel_unavailable

        def _retrieve(channel, **kw):
            channel_id = kw["index"].removesuffix("-index")
            if channel_id == "video":
                return channel_unavailable(
                    channel_id, kw["index"], reason="route_unreachable", detail="timeout"
                )
            return channel_ok(channel_id, kw["index"], documents=[{"id": channel_id}])

        _install_retrieval(monkeypatch, _retrieve)

        targets = (_target("audio"), _target("video"))
        outcomes = (_placeholder("audio"), _placeholder("video"))

        result = _retrieve_semantic_outcomes(
            outcomes,
            targets,
            query_text="q",
            tenant_id="t-1",
            semantic_requested=True,
        )

        assert [o.channel_id for o in result] == ["audio", "video"]
        assert result[0].state is ChannelState.OK
        assert result[1].state is ChannelState.UNAVAILABLE
        assert result[1].reason == "route_unreachable"


class TestTheWorkerCeilingIsABound:
    def test_the_pool_never_exceeds_the_declared_ceiling(self, lanes, monkeypatch):
        """The lane count comes from the PROFILE, which an operator edits. An unbounded
        pool would let a profile author decide how many concurrent k-NN queries one
        search issues at the cluster.

        Measured by watching peak concurrency with more lanes than the ceiling allows.
        """
        monkeypatch.setattr(content_search, "_MAX_VECTOR_LANE_WORKERS", 2)

        lock = threading.Lock()
        live = 0
        peak = 0

        def _retrieve(channel, **kw):
            nonlocal live, peak
            with lock:
                live += 1
                peak = max(peak, live)
            time.sleep(0.05)
            with lock:
                live -= 1
            channel_id = kw["index"].removesuffix("-index")
            return channel_ok(channel_id, kw["index"], documents=[])

        _install_retrieval(monkeypatch, _retrieve)

        ids = ("a", "b", "c", "d", "e")
        targets = tuple(_target(c) for c in ids)
        outcomes = tuple(_placeholder(c) for c in ids)

        result = _retrieve_semantic_outcomes(
            outcomes,
            targets,
            query_text="q",
            tenant_id="t-1",
            semantic_requested=True,
        )

        assert peak <= 2, f"peak concurrency {peak} exceeded the ceiling of 2"
        assert [o.channel_id for o in result] == list(ids)
