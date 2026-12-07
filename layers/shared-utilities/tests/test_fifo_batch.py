"""``FifoGroupGate``: stop each SQS FIFO message group at its first failure."""

from shared_utilities.fifo_batch import FifoGroupGate, message_group_id


def _rec(group: str | None) -> dict:
    return {"messageId": "m", "attributes": {"MessageGroupId": group} if group else {}}


def test_group_id_is_read_from_the_record_attributes():
    assert message_group_id(_rec("g1")) == "g1"
    assert message_group_id(_rec(None)) is None
    assert message_group_id({"messageId": "m"}) is None


def test_a_failed_group_blocks_its_later_records():
    gate = FifoGroupGate()
    assert not gate.blocked(_rec("g1"))
    gate.fail(_rec("g1"))
    assert gate.blocked(_rec("g1"))
    assert gate.failed_groups == frozenset({"g1"})


def test_other_groups_are_not_blocked():
    gate = FifoGroupGate()
    gate.fail(_rec("g1"))
    assert not gate.blocked(_rec("g2"))


def test_a_standard_queue_record_is_never_blocked():
    gate = FifoGroupGate()
    gate.fail(_rec(None))
    assert not gate.blocked(_rec(None))
    assert gate.failed_groups == frozenset()
