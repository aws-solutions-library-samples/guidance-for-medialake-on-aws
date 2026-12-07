"""ReviewReader: the review's status and pinned versions, read from the Reviews table."""

from __future__ import annotations

from infra.review_reader import ReviewReader


class _Table:
    def __init__(self, item, pages):
        self.item = item
        self.pages = pages
        self.queries = []

    def get_item(self, Key):  # noqa: N803 - boto3 spelling
        assert Key == {"PK": "TENANT#t1#REVIEW#r1", "SK": "METADATA"}
        return {"Item": self.item} if self.item else {}

    def query(self, **kwargs):
        self.queries.append(kwargs)
        return self.pages[len(self.queries) - 1]


class _Resource:
    def __init__(self, table):
        self._table = table

    def Table(self, name):  # noqa: N802 - boto3 spelling
        return self._table


def _reader(table):
    return ReviewReader(table_name="reviews", dynamodb_resource=_Resource(table))


def test_reads_status_assets_and_pins_across_pages():
    table = _Table(
        {"status": "in_progress", "assets": [{"asset_id": "a1"}]},
        [
            {
                "Items": [
                    {
                        "asset_id": "a1",
                        "subject": {"metadata": {"versions": {"reframe.crop.9x16": 3}}},
                    }
                ],
                "LastEvaluatedKey": {"k": 1},
            },
            {"Items": [{"asset_id": "a1", "subject": {"metadata": {"versions": {"x.y": "2"}}}}]},
        ],
    )
    pin = _reader(table).get("t1", "r1")
    assert pin.status == "in_progress"
    assert pin.asset_ids == ("a1",)
    assert pin.versions == {"reframe.crop.9x16": 3, "x.y": 2}
    assert table.queries[1]["ExclusiveStartKey"] == {"k": 1}


def test_a_missing_review_is_none():
    assert _reader(_Table(None, [])).get("t1", "r1") is None


def test_ids_with_key_separators_are_refused():
    assert _reader(_Table({"status": "x"}, [])).get("t1", "r#1") is None
