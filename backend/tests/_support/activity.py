"""An ActivityContext for tests that write entities."""

from __future__ import annotations


def make_test_ctx(user_id: str = "u-1"):
    """A user-attributed context; import lazily so domain paths are set up first."""
    from domain.activity import ActivityContext

    return ActivityContext(stamp={"origin": "user", "actor": {"kind": "user", "id": user_id}})


class ctx_for:  # noqa: N801 - reads as a matcher at the call site
    """Matches any ActivityContext whose actor is *user_id* (for mock call assertions)."""

    def __init__(self, user_id: str):
        self.user_id = user_id

    def __eq__(self, other: object) -> bool:
        return getattr(other, "actor_id", None) == self.user_id

    def __repr__(self) -> str:
        return f"ctx_for({self.user_id!r})"


def committing(publish, result_for):
    """A repository-method side effect that "commits" the call's events.

    Writes now carry their domain events (``event_for``) into the transaction and
    the relay publishes them. A test that mocks the repository can wrap its fake
    result with this: when the fake returns a state, each event built from it is
    passed to ``publish`` — the same observable a route test used to assert on.
    """

    def side_effect(*args, **kwargs):
        state = result_for(*args, **kwargs)
        builder = kwargs.get("event_for")
        if state is not None and builder is not None:
            built = builder(state)
            for event in built if isinstance(built, (list, tuple)) else [built]:
                if event is not None:
                    publish(event)
        return state

    return side_effect


def forward_committed(module_name: str, writes) -> None:
    """Hand each committed write's events to ``<module>.publish_event``.

    For in-memory repository fakes: the route tests patch ``publish_event`` on the
    route module (``create=True``) and assert on it. Events now ride the write, so
    the fake forwards what the real transaction would commit to that same mock.
    """
    import sys

    target = getattr(sys.modules.get(module_name), "publish_event", None)
    if target is None:
        return
    for write in writes:
        for event in getattr(write, "events", None) or []:
            target(event)
